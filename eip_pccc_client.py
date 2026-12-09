"""
Cliente EtherNet/IP + CIP Execute PCCC (0x4B) em Python puro (TCP porta 44818).

Permite ler e escrever tabelas de dados em CLPs Rockwell reais (MicroLogix 1100/1400,
SLC 5/05) ou no proprio simulador Python, tanto via API/Interface Web quanto por linha
de comando (CLI).
"""

from __future__ import annotations

import argparse
import logging
import socket
import struct
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from pccc_memory import (
    FILE_TYPE_LETTER_TO_CODE,
    decode_slc_string,
    encode_slc_string,
    infer_pccc_data_type,
    parse_pccc_address,
)

logger = logging.getLogger("eip_pccc_client")

# Comandos de encapsulamento EtherNet/IP
EIP_LIST_IDENTITY = 0x0063
EIP_REGISTER_SESSION = 0x0065
EIP_UNREGISTER_SESSION = 0x0066
EIP_SEND_RR_DATA = 0x006F

# CPF Item IDs
CPF_NULL_ADDR = 0x0000
CPF_UNCONNECTED_DATA = 0x00B2

# Servicos CIP
CIP_EXECUTE_PCCC = 0x4B
CIP_UNCONNECTED_SEND = 0x52

# Descricoes amigaveis de erros PCCC (STS / EXT STS)
PCCC_STS_MESSAGES: Dict[int, str] = {
    0x10: "Comando ou formato ilegal (verifique endereco/tamanho)",
    0x20: "Host com problema para comunicar",
    0x30: "No remoto ausente ou desconectado",
    0x40: "Host nao conseguiu concluir funcao por falha de hardware",
    0x50: "Erro de protecao de endereco / memoria",
    0x60: "Funcao nao permitida devido a protecao de comando",
    0x70: "Processador em modo PROGRAM",
    0x80: "Arquivo de compatibilidade ausente ou corrompido",
    0xF0: "Erro estendido no codigo EXT_STS",
}

PCCC_EXT_STS_MESSAGES: Dict[int, str] = {
    0x01: "Campo com valor ilegal",
    0x02: "Menos niveis especificados no endereco que o necessario",
    0x03: "Mais niveis especificados no endereco que o necessario",
    0x04: "Arquivo/tabela de dados nao encontrado no CLP",
    0x05: "Tipo de arquivo incorreto para o endereco informado",
    0x06: "Endereco/elemento fora da faixa da tabela de dados",
    0x07: "Nao e possivel expandir tabela de dados",
    0x08: "Dados ou arquivo muito grande",
    0x09: "Tamanho da transacao mais endereco excede limite",
    0x11: "Arquivo protegido contra escrita",
    0x1E: "Falha ao executar comando de leitura/escrita",
}


class EIPPCCCError(Exception):
    """Erro de protocolo EtherNet/IP, CIP ou PCCC."""


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Conexao encerrada pelo dispositivo remoto")
        buf.extend(chunk)
    return bytes(buf)


def _encode_pccc_field(value: int) -> bytes:
    """Codifica campo de endereco PCCC (1 byte se < 255, senao 0xFF + uint16 LE)."""
    if value < 0 or value > 0xFFFF:
        raise ValueError(f"Campo PCCC fora da faixa (0..65535): {value}")
    if value < 0xFF:
        return bytes([value])
    return bytes([0xFF]) + struct.pack("<H", value)


def _now_str() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


def _parse_bool_value(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in ("1", "true", "on", "sim", "yes", "verdadeiro"):
            return True
        if norm in ("0", "false", "off", "nao", "não", "no", "falso"):
            return False
        raise ValueError(f"Valor booleano invalido: {value!r} (use true/false ou 1/0)")
    return bool(value)


class EIPPCCCClient:
    """
    Cliente sincrono EtherNet/IP + CIP Execute PCCC (0x4B).

    Uso rapido em scripts Python:
        with EIPPCCCClient("192.168.0.10") as plc:
            print(plc.list_identity())
            print(plc.read("C5:0.ACC"))
            plc.write("N7:0", 1234)
    """

    def __init__(
        self,
        host: str,
        port: int = 44818,
        timeout: float = 3.0,
        route_slot: Optional[int] = None,
        vendor_id: int = 0x0001,
        serial_number: int = 0x11223344,
    ):
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self.route_slot = route_slot
        self.vendor_id = vendor_id
        self.serial_number = serial_number

        self._sock: Optional[socket.socket] = None
        self._session_handle: int = 0
        self._tns: int = 1
        self._lock = threading.RLock()
        self.identity: Optional[Dict[str, Any]] = None

    @property
    def connected(self) -> bool:
        return self._sock is not None and self._session_handle != 0

    def __enter__(self) -> "EIPPCCCClient":
        self.connect()
        return self

    def __exit__(self, _exc_type, _exc_val, _exc_tb) -> None:
        self.disconnect()

    def _next_tns(self) -> int:
        tns = self._tns
        self._tns = (self._tns + 1) & 0xFFFF
        if self._tns == 0:
            self._tns = 1
        return tns

    def connect(self) -> Dict[str, Any]:
        """Abre conexao TCP, registra sessao EtherNet/IP e consulta ListIdentity."""
        with self._lock:
            self.disconnect()
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            sock.settimeout(self.timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._sock = sock
            try:
                _rcmd, rsess, rsts, _rdata = self._send_eip(
                    EIP_REGISTER_SESSION,
                    0,
                    struct.pack("<HH", 1, 0),
                )
                if rsts != 0 or rsess == 0:
                    raise EIPPCCCError(f"RegisterSession falhou (status=0x{rsts:08X}, handle=0x{rsess:08X})")
                self._session_handle = rsess
                try:
                    self.identity = self.list_identity()
                except Exception as exc:
                    logger.debug("ListIdentity opcional falhou em %s:%d (%s)", self.host, self.port, exc)
                    self.identity = None
            except Exception:
                self.disconnect()
                raise

            logger.info(
                "Conectado a %s:%d (session=0x%08X, produto=%s)",
                self.host,
                self.port,
                self._session_handle,
                self.identity.get("product_name") if self.identity else "desconhecido",
            )
            return {
                "host": self.host,
                "port": self.port,
                "session_handle": f"0x{self._session_handle:08X}",
                "identity": self.identity,
            }

    def disconnect(self) -> None:
        """Encerra sessao EtherNet/IP e fecha o socket TCP."""
        with self._lock:
            sock = self._sock
            sess = self._session_handle
            self._sock = None
            self._session_handle = 0
            if sock is not None:
                if sess:
                    try:
                        hdr = struct.pack("<HHII8sI", EIP_UNREGISTER_SESSION, 0, sess, 0, b"PYPCCC00", 0)
                        sock.sendall(hdr)
                    except OSError:
                        pass
                try:
                    sock.close()
                except OSError:
                    pass

    def _send_eip(self, cmd: int, session: int, data: bytes) -> Tuple[int, int, int, bytes]:
        if self._sock is None:
            raise EIPPCCCError("Cliente nao conectado")
        ctx = b"PYPCCC01"
        header = struct.pack("<HHII8sI", cmd, len(data), session, 0, ctx, 0)
        self._sock.sendall(header + data)

        resp_hdr = _recv_exact(self._sock, 24)
        rcmd, rlen, rsess, rsts, _rctx, _ropts = struct.unpack("<HHII8sI", resp_hdr)
        rdata = _recv_exact(self._sock, rlen) if rlen > 0 else b""
        return rcmd, rsess, rsts, rdata

    def list_identity(self) -> Optional[Dict[str, Any]]:
        """Envia ListIdentity (0x0063) e decodifica a identificacao do CLP."""
        with self._lock:
            _rcmd, _rsess, rsts, rdata = self._send_eip(EIP_LIST_IDENTITY, self._session_handle, b"")
            if rsts != 0 or len(rdata) < 6:
                return None
            item_count = struct.unpack_from("<H", rdata, 0)[0]
            if item_count < 1:
                return None
            type_id, item_len = struct.unpack_from("<HH", rdata, 2)
            if type_id != 0x000C or len(rdata) < 6 + item_len:
                return None
            item = rdata[6 : 6 + item_len]
            if len(item) < 33:
                return None

            _encap_ver = struct.unpack_from("<H", item, 0)[0]
            _sin_family, sin_port = struct.unpack_from(">hH", item, 2)
            ip_str = socket.inet_ntoa(item[6:10])
            vendor_id, device_type, product_code, rev_major, rev_minor, status, serial = struct.unpack_from(
                "<HHHBBHI", item, 18
            )
            name_len = item[32]
            product_name = item[33 : 33 + name_len].decode("ascii", errors="replace").strip("\x00 ")
            return {
                "ip": ip_str,
                "port": sin_port,
                "vendor_id": vendor_id,
                "device_type": device_type,
                "product_code": product_code,
                "revision": f"{rev_major}.{rev_minor:02d}",
                "status": f"0x{status:04X}",
                "serial": f"0x{serial:08X}",
                "product_name": product_name,
            }

    def _execute_pccc(self, pccc_req: bytes) -> bytes:
        """Encapsula um comando PCCC em CIP Execute PCCC (0x4B) + SendRRData (0x006F)."""
        if not self.connected:
            raise EIPPCCCError("Cliente nao conectado ao CLP")

        # CIP Execute PCCC (0x4B) -> Class 0x67, Instance 0x01
        cip_hdr = bytes([CIP_EXECUTE_PCCC, 0x02, 0x20, 0x67, 0x24, 0x01])
        req_id = struct.pack("<BHI", 7, self.vendor_id, self.serial_number)
        cip_payload = cip_hdr + req_id + pccc_req

        # Opcional: Unconnected Send (0x52) para roteamento via backplane (ex: ControlLogix)
        if self.route_slot is not None:
            route = bytes([0x01, self.route_slot & 0xFF])
            pad = b"\x00" if len(cip_payload) % 2 == 1 else b""
            cip_payload = (
                bytes([CIP_UNCONNECTED_SEND, 0x02, 0x20, 0x06, 0x24, 0x01])
                + struct.pack("<BBH", 0x0A, 0xF0, len(cip_payload))
                + cip_payload
                + pad
                + struct.pack("<BB", len(route) // 2, 0)
                + route
            )

        rr_payload = (
            struct.pack("<IH", 0, 5)                     # Interface Handle = 0, Timeout = 5s
            + struct.pack("<H", 2)                       # 2 CPF items
            + struct.pack("<HH", CPF_NULL_ADDR, 0)
            + struct.pack("<HH", CPF_UNCONNECTED_DATA, len(cip_payload))
            + cip_payload
        )

        with self._lock:
            _rcmd, _rsess, rsts, rdata = self._send_eip(EIP_SEND_RR_DATA, self._session_handle, rr_payload)

        if rsts != 0:
            raise EIPPCCCError(f"Erro EtherNet/IP SendRRData (status=0x{rsts:08X})")
        if len(rdata) < 8:
            raise EIPPCCCError("Resposta SendRRData truncada")

        # Parse CPF items
        item_count = struct.unpack_from("<H", rdata, 6)[0]
        pos = 8
        cip_reply = b""
        for _ in range(item_count):
            if pos + 4 > len(rdata):
                break
            type_id, item_len = struct.unpack_from("<HH", rdata, pos)
            pos += 4
            item_data = rdata[pos : pos + item_len]
            pos += item_len
            if type_id == CPF_UNCONNECTED_DATA:
                cip_reply = item_data
                break

        if len(cip_reply) < 4:
            raise EIPPCCCError("Resposta CIP vazia ou truncada")

        reply_service = cip_reply[0]
        general_status = cip_reply[2]
        ext_status_words = cip_reply[3]
        body_offset = 4 + ext_status_words * 2

        if general_status != 0x00:
            ext_hex = cip_reply[4:body_offset].hex().upper()
            raise EIPPCCCError(
                f"Erro CIP servico 0x{reply_service:02X}: status=0x{general_status:02X}"
                + (f" ext=0x{ext_hex}" if ext_hex else "")
            )

        if reply_service != (CIP_EXECUTE_PCCC | 0x80):
            raise EIPPCCCError(f"Resposta CIP inesperada: 0x{reply_service:02X} (esperado 0xCB)")

        if body_offset >= len(cip_reply):
            raise EIPPCCCError("Resposta Execute PCCC sem Requestor ID")

        req_id_len = cip_reply[body_offset]
        pccc_offset = body_offset + req_id_len
        if pccc_offset + 4 > len(cip_reply):
            raise EIPPCCCError("Resposta PCCC truncada")

        pccc_reply = cip_reply[pccc_offset:]
        pccc_sts = pccc_reply[1]
        if pccc_sts != 0x00:
            msg = PCCC_STS_MESSAGES.get(pccc_sts, f"Codigo de erro PCCC 0x{pccc_sts:02X}")
            if pccc_sts == 0xF0 and len(pccc_reply) >= 5:
                ext_sts = pccc_reply[4]
                ext_msg = PCCC_EXT_STS_MESSAGES.get(ext_sts, f"EXT_STS=0x{ext_sts:02X}")
                raise EIPPCCCError(f"Erro PCCC 0xF0/0x{ext_sts:02X}: {ext_msg}")
            raise EIPPCCCError(f"Erro PCCC 0x{pccc_sts:02X}: {msg}")

        return pccc_reply[4:]

    def read_raw(
        self,
        file_type_code: int,
        file_num: int,
        elem_num: int,
        sub_elem: int,
        byte_size: int,
    ) -> bytes:
        """Executa Protected Typed Logical Read (CMD 0x0F, FNC 0xA2)."""
        tns = self._next_tns()
        pccc_cmd = (
            struct.pack("<BBHBB", 0x0F, 0x00, tns, 0xA2, byte_size)
            + _encode_pccc_field(file_num)
            + bytes([file_type_code])
            + _encode_pccc_field(elem_num)
            + _encode_pccc_field(sub_elem)
        )
        data = self._execute_pccc(pccc_cmd)
        if len(data) < byte_size:
            raise EIPPCCCError(f"Leitura PCCC retornou {len(data)}B (esperado {byte_size}B)")
        return data[:byte_size]

    def write_raw(
        self,
        file_type_code: int,
        file_num: int,
        elem_num: int,
        sub_elem: int,
        data: bytes,
    ) -> None:
        """Executa Protected Typed Logical Write (CMD 0x0F, FNC 0xAA)."""
        tns = self._next_tns()
        pccc_cmd = (
            struct.pack("<BBHBB", 0x0F, 0x00, tns, 0xAA, len(data))
            + _encode_pccc_field(file_num)
            + bytes([file_type_code])
            + _encode_pccc_field(elem_num)
            + _encode_pccc_field(sub_elem)
            + data
        )
        self._execute_pccc(pccc_cmd)

    def write_masked(
        self,
        file_type_code: int,
        file_num: int,
        elem_num: int,
        sub_elem: int,
        mask: bytes,
        data: bytes,
    ) -> None:
        """Executa Protected Typed Logical Write with Mask (CMD 0x0F, FNC 0xAB)."""
        if len(mask) != len(data):
            raise ValueError("Mascara e dados devem ter o mesmo tamanho")
        tns = self._next_tns()
        pccc_cmd = (
            struct.pack("<BBHBB", 0x0F, 0x00, tns, 0xAB, len(data))
            + _encode_pccc_field(file_num)
            + bytes([file_type_code])
            + _encode_pccc_field(elem_num)
            + _encode_pccc_field(sub_elem)
            + mask
            + data
        )
        self._execute_pccc(pccc_cmd)

    def read(self, address: str) -> Any:
        """Le um endereco PCCC (ex: 'N7:0', 'C5:0.ACC', 'B3:0/0', 'F8:0', 'L9:0', 'ST10:0')."""
        letter, file_num, elem_num, sub_elem, bit_num = parse_pccc_address(address)
        type_code = FILE_TYPE_LETTER_TO_CODE.get(letter)
        if type_code is None:
            raise ValueError(f"Tipo de arquivo PCCC nao suportado: {letter}")

        if bit_num is not None:
            raw = self.read_raw(type_code, file_num, elem_num, sub_elem, 2)
            word = struct.unpack("<H", raw)[0]
            return bool((word >> bit_num) & 1)

        if letter in ("N", "B", "O", "I", "S", "T", "C", "R", "A"):
            raw = self.read_raw(type_code, file_num, elem_num, sub_elem, 2)
            return struct.unpack("<h", raw)[0]

        if letter == "F":
            raw = self.read_raw(type_code, file_num, elem_num, sub_elem, 4)
            return round(struct.unpack("<f", raw)[0], 6)

        if letter == "L":
            raw = self.read_raw(type_code, file_num, elem_num, sub_elem, 4)
            return struct.unpack("<i", raw)[0]

        if letter == "ST":
            raw = self.read_raw(type_code, file_num, elem_num, sub_elem, 84)
            return decode_slc_string(raw)

        raise ValueError(f"Tipo de arquivo PCCC nao suportado para leitura: {letter}")

    def write(self, address: str, value: Any) -> Any:
        """Escreve em um endereco PCCC (usa mascara 0xAB para bits e escrita 0xAA para demais tipos)."""
        letter, file_num, elem_num, sub_elem, bit_num = parse_pccc_address(address)
        type_code = FILE_TYPE_LETTER_TO_CODE.get(letter)
        if type_code is None:
            raise ValueError(f"Tipo de arquivo PCCC nao suportado: {letter}")

        if bit_num is not None:
            bval = _parse_bool_value(value)
            mask = struct.pack("<H", 1 << bit_num)
            data = struct.pack("<H", (1 << bit_num) if bval else 0)
            self.write_masked(type_code, file_num, elem_num, sub_elem, mask, data)
            return bval

        if letter in ("N", "B", "O", "I", "S", "T", "C", "R", "A"):
            ival = max(-32768, min(32767, int(float(value))))
            self.write_raw(type_code, file_num, elem_num, sub_elem, struct.pack("<h", ival))
            return ival

        if letter == "F":
            fval = float(value)
            packed = struct.pack("<f", fval)
            self.write_raw(type_code, file_num, elem_num, sub_elem, packed)
            return round(struct.unpack("<f", packed)[0], 6)

        if letter == "L":
            lval = max(-2147483648, min(2147483647, int(float(value))))
            self.write_raw(type_code, file_num, elem_num, sub_elem, struct.pack("<i", lval))
            return lval

        if letter == "ST":
            sval = str(value)[:82]
            self.write_raw(type_code, file_num, elem_num, sub_elem, encode_slc_string(sval))
            return sval

        raise ValueError(f"Tipo de arquivo PCCC nao suportado para escrita: {letter}")


@dataclass
class WatchItem:
    address: str
    name: str
    data_type: str
    description: str = ""
    value: Any = None
    last_updated: str = ""
    last_error: str = ""


class PCCCClientManager:
    """
    Gerenciador thread-safe com polling em segundo plano para integracao com a Interface Web.
    Permite conectar a um CLP Rockwell real (ou ao proprio simulador), monitorar uma
    watchlist de enderecos PCCC e realizar leituras/escritas sob demanda.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._client: Optional[EIPPCCCClient] = None
        self._host: str = ""
        self._port: int = 44818
        self._poll_interval_ms: int = 500
        self._timeout: float = 3.0
        self._route_slot: Optional[int] = None
        self._session_handle: str = ""
        self._identity: Optional[Dict[str, Any]] = None
        self._last_error: str = ""
        self._last_rtt_ms: Optional[float] = None
        self._polling_active: bool = False
        self._stop_event = threading.Event()
        self._poll_thread: Optional[threading.Thread] = None

        self._watchlist: List[WatchItem] = [
            WatchItem(address="C5:0.ACC", name="Contador_ACC", data_type="INT", description="Acumulador do contador C5:0"),
            WatchItem(address="N7:0", name="Inteiro_N7_0", data_type="INT", description="Registrador inteiro N7:0"),
            WatchItem(address="B3:0/0", name="Bit_B3_0_0", data_type="BOOL", description="Bit booleano B3:0/0"),
        ]
        self._events: deque = deque(maxlen=200)
        self.stats: Dict[str, int] = {"reads": 0, "writes": 0, "errors": 0}

    def add_event(self, source: str, action: str, detail: str) -> None:
        entry = {
            "time": _now_str(),
            "source": source,
            "action": action,
            "detail": detail,
        }
        with self._lock:
            self._events.appendleft(entry)

    def connect(
        self,
        host: str,
        port: int = 44818,
        poll_interval_ms: int = 500,
        timeout: float = 3.0,
        route_slot: Optional[int] = None,
    ) -> Dict[str, Any]:
        clean_host = host.strip()
        if not clean_host:
            raise ValueError("Informe o IP ou hostname do CLP Rockwell")
        port_int = int(port)
        interval_ms = max(100, min(60000, int(poll_interval_ms)))
        timeout_f = max(0.5, min(30.0, float(timeout)))
        slot_val = None if route_slot in (None, "") else int(route_slot)

        self.disconnect(silent=True)

        client = EIPPCCCClient(
            host=clean_host,
            port=port_int,
            timeout=timeout_f,
            route_slot=slot_val,
        )
        t0 = time.perf_counter()
        try:
            info = client.connect()
        except Exception as exc:
            with self._lock:
                self._host = clean_host
                self._port = port_int
                self._last_error = str(exc)
                self.stats["errors"] += 1
            self.add_event(f"{clean_host}:{port_int}", "ERROR", f"Falha ao conectar: {exc}")
            raise

        rtt_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        with self._lock:
            self._client = client
            self._host = clean_host
            self._port = port_int
            self._poll_interval_ms = interval_ms
            self._timeout = timeout_f
            self._route_slot = slot_val
            self._session_handle = info["session_handle"]
            self._identity = info.get("identity")
            self._last_error = ""
            self._last_rtt_ms = rtt_ms
            self._polling_active = True
            self._stop_event.clear()

            for item in self._watchlist:
                item.last_error = ""

            self._poll_thread = threading.Thread(
                target=self._poll_loop,
                name="eip-pccc-client-poll",
                daemon=True,
            )
            self._poll_thread.start()

        prod = (self._identity or {}).get("product_name") or "CLP EtherNet/IP"
        self.add_event(
            f"{clean_host}:{port_int}",
            "CONNECT",
            f"Conectado ({prod}, sessao {self._session_handle}, {rtt_ms} ms)",
        )
        return self.get_state_snapshot()

    def disconnect(self, silent: bool = False) -> None:
        self._stop_event.set()
        thread = self._poll_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

        with self._lock:
            was_connected = self._client is not None
            target = f"{self._host}:{self._port}" if self._host else "CLIENTE"
            client = self._client
            self._client = None
            self._poll_thread = None
            self._polling_active = False
            self._session_handle = ""

        if client is not None:
            client.disconnect()
            if not silent and was_connected:
                self.add_event(target, "DISCONNECT", "Sessao encerrada pelo usuario")

    def set_polling(self, enabled: bool, poll_interval_ms: Optional[int] = None) -> Dict[str, Any]:
        with self._lock:
            self._polling_active = bool(enabled)
            if poll_interval_ms is not None:
                self._poll_interval_ms = max(100, min(60000, int(poll_interval_ms)))
        self.add_event(
            "CLIENTE",
            "CONFIG",
            f"Polling {'ativado' if self._polling_active else 'pausado'} ({self._poll_interval_ms} ms)",
        )
        return self.get_state_snapshot()

    def add_watch(self, address: str, name: str = "", description: str = "") -> Dict[str, Any]:
        # Valida sintaxe PCCC antes de adicionar
        parse_pccc_address(address)
        norm_addr = address.strip().upper()
        dtype = infer_pccc_data_type(norm_addr)
        clean_name = name.strip() or norm_addr
        clean_desc = description.strip()

        with self._lock:
            for item in self._watchlist:
                if item.address == norm_addr:
                    item.name = clean_name
                    item.description = clean_desc
                    item.data_type = dtype
                    break
            else:
                self._watchlist.append(
                    WatchItem(
                        address=norm_addr,
                        name=clean_name,
                        data_type=dtype,
                        description=clean_desc,
                    )
                )
        self.add_event("CLIENTE", "ADD_TAG", f"Monitorando {clean_name} ({norm_addr})")

        # Se ja estiver conectado, faz uma leitura imediata para popular o valor
        if self._client is not None and self._client.connected:
            try:
                self.read_once(norm_addr, log_success=False)
            except Exception:
                pass
        return self.get_state_snapshot()

    def remove_watch(self, address: str) -> Dict[str, Any]:
        norm_addr = address.strip().upper()
        with self._lock:
            self._watchlist = [w for w in self._watchlist if w.address != norm_addr]
        self.add_event("CLIENTE", "DEL_TAG", f"Removido da watchlist: {norm_addr}")
        return self.get_state_snapshot()

    def read_once(self, address: str, log_success: bool = True) -> Dict[str, Any]:
        parse_pccc_address(address)
        norm_addr = address.strip().upper()
        dtype = infer_pccc_data_type(norm_addr)

        client = self._client
        if client is None or not client.connected:
            raise EIPPCCCError("Conecte primeiro a um CLP antes de ler enderecos")

        t0 = time.perf_counter()
        try:
            val = client.read(norm_addr)
            rtt_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        except Exception as exc:
            with self._lock:
                self.stats["errors"] += 1
                self._last_error = str(exc)
                for item in self._watchlist:
                    if item.address == norm_addr:
                        item.last_error = str(exc)
            self.add_event(f"{self._host}:{self._port}", "ERROR", f"READ {norm_addr}: {exc}")
            if isinstance(exc, (ConnectionError, OSError, TimeoutError)):
                self._handle_connection_drop(str(exc))
            raise

        now = _now_str()
        with self._lock:
            self.stats["reads"] += 1
            self._last_rtt_ms = rtt_ms
            self._last_error = ""
            for item in self._watchlist:
                if item.address == norm_addr:
                    item.value = val
                    item.last_updated = now
                    item.last_error = ""

        if log_success:
            self.add_event(f"{self._host}:{self._port}", "READ", f"{norm_addr} -> {val!r} ({rtt_ms} ms)")
        return {"address": norm_addr, "type": dtype, "value": val, "rtt_ms": rtt_ms}

    def write_once(self, address: str, value: Any) -> Dict[str, Any]:
        parse_pccc_address(address)
        norm_addr = address.strip().upper()
        dtype = infer_pccc_data_type(norm_addr)

        client = self._client
        if client is None or not client.connected:
            raise EIPPCCCError("Conecte primeiro a um CLP antes de escrever enderecos")

        t0 = time.perf_counter()
        try:
            stored = client.write(norm_addr, value)
            rtt_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        except Exception as exc:
            with self._lock:
                self.stats["errors"] += 1
                self._last_error = str(exc)
            self.add_event(f"{self._host}:{self._port}", "ERROR", f"WRITE {norm_addr}: {exc}")
            if isinstance(exc, (ConnectionError, OSError, TimeoutError)):
                self._handle_connection_drop(str(exc))
            raise

        now = _now_str()
        with self._lock:
            self.stats["writes"] += 1
            self._last_rtt_ms = rtt_ms
            self._last_error = ""
            for item in self._watchlist:
                if item.address == norm_addr:
                    item.value = stored
                    item.last_updated = now
                    item.last_error = ""

        self.add_event(f"{self._host}:{self._port}", "WRITE", f"{norm_addr} <- {stored!r} ({rtt_ms} ms)")
        return {"address": norm_addr, "type": dtype, "value": stored, "rtt_ms": rtt_ms}

    def _handle_connection_drop(self, reason: str) -> None:
        self._stop_event.set()
        with self._lock:
            client = self._client
            self._client = None
            self._polling_active = False
            self._session_handle = ""
            self._last_error = f"Conexao perdida: {reason}"
            target = f"{self._host}:{self._port}" if self._host else "CLIENTE"
        if client is not None:
            client.disconnect()
            self.add_event(target, "DISCONNECT", f"Conexao perdida: {reason}")

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                active = self._polling_active
                client = self._client
                interval_s = self._poll_interval_ms / 1000.0
                addresses = [w.address for w in self._watchlist]

            if client is None or not client.connected:
                break

            if active and addresses:
                for addr in addresses:
                    if self._stop_event.is_set():
                        break
                    try:
                        self.read_once(addr, log_success=False)
                    except EIPPCCCError:
                        # Erro PCCC de um endereco especifico (ex: tabela inexistente) nao derruba a conexao
                        continue
                    except Exception:
                        break

            self._stop_event.wait(interval_s)

    def get_state_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            connected = self._client is not None and self._client.connected
            return {
                "connected": connected,
                "polling_active": self._polling_active and connected,
                "host": self._host,
                "port": self._port,
                "poll_interval_ms": self._poll_interval_ms,
                "route_slot": self._route_slot,
                "session_handle": self._session_handle,
                "identity": self._identity,
                "last_error": self._last_error,
                "last_rtt_ms": self._last_rtt_ms,
                "stats": dict(self.stats),
                "watchlist": [
                    {
                        "name": w.name,
                        "address": w.address,
                        "type": w.data_type,
                        "description": w.description,
                        "value": w.value,
                        "last_updated": w.last_updated,
                        "last_error": w.last_error,
                    }
                    for w in self._watchlist
                ],
                "events": list(self._events)[:80],
            }


def _cli_main() -> None:
    parser = argparse.ArgumentParser(
        description="Cliente EtherNet/IP PCCC (linha de comando) para CLPs Rockwell MicroLogix / SLC 500"
    )
    parser.add_argument("host", help="IP ou hostname do CLP Rockwell (ex: 192.168.0.10 ou 127.0.0.1)")
    parser.add_argument("--port", type=int, default=44818, help="Porta TCP EtherNet/IP (padrao: 44818)")
    parser.add_argument("--timeout", type=float, default=3.0, help="Timeout de comunicacao em segundos (padrao: 3.0)")
    parser.add_argument("--slot", type=int, default=None, help="Slot de roteamento opcional (Unconnected Send 0x52)")
    parser.add_argument("--identity", action="store_true", help="Exibe a identidade EtherNet/IP (ListIdentity) do CLP")
    parser.add_argument("--read", nargs="+", metavar="ADDR", help="Le um ou mais enderecos PCCC (ex: N7:0 C5:0.ACC)")
    parser.add_argument("--write", nargs=2, metavar=("ADDR", "VALUE"), help="Escreve um valor em um endereco PCCC")
    parser.add_argument("--watch", nargs="+", metavar="ADDR", help="Monitora enderecos continuamente ate Ctrl+C")
    parser.add_argument("--interval", type=float, default=0.5, help="Intervalo do --watch em segundos (padrao: 0.5)")
    args = parser.parse_args()

    if not any([args.identity, args.read, args.write, args.watch]):
        args.identity = True

    try:
        with EIPPCCCClient(args.host, port=args.port, timeout=args.timeout, route_slot=args.slot) as plc:
            if args.identity:
                print("Identidade do CLP:", plc.identity or "Nao informada pelo dispositivo")

            if args.write:
                addr, raw_val = args.write
                stored = plc.write(addr, raw_val)
                print(f"[WRITE] {addr.upper()} <- {stored!r}")

            if args.read:
                for addr in args.read:
                    val = plc.read(addr)
                    print(f"[READ]  {addr.upper()} = {val!r}")

            if args.watch:
                print(f"Monitorando {', '.join(a.upper() for a in args.watch)} a cada {args.interval}s (Ctrl+C para sair)...")
                try:
                    while True:
                        ts = datetime.now().strftime("%H:%M:%S")
                        parts = []
                        for addr in args.watch:
                            try:
                                val = plc.read(addr)
                                parts.append(f"{addr.upper()}={val!r}")
                            except EIPPCCCError as exc:
                                parts.append(f"{addr.upper()}=ERRO({exc})")
                        print(f"[{ts}] " + " | ".join(parts))
                        time.sleep(max(0.1, args.interval))
                except KeyboardInterrupt:
                    print("\nMonitoramento encerrado.")
    except Exception as exc:
        print(f"[ERRO] {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    _cli_main()
