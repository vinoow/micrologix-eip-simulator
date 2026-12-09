"""
Servidor EtherNet/IP + CIP + PCCC em Python puro (TCP porta 44818).
Compativel com CLPs Rockwell (SLC 500 / MicroLogix) e clientes EtherNet/IP CIP PCCC.
"""

from __future__ import annotations

import logging
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from pccc_memory import PCCCMemory

logger = logging.getLogger("eip_pccc")

# Comandos de encapsulamento EtherNet/IP
EIP_NOP = 0x0000
EIP_LIST_SERVICES = 0x0004
EIP_LIST_IDENTITY = 0x0063
EIP_LIST_INTERFACES = 0x0064
EIP_REGISTER_SESSION = 0x0065
EIP_UNREGISTER_SESSION = 0x0066
EIP_SEND_RR_DATA = 0x006F
EIP_SEND_UNIT_DATA = 0x0070

# CPF Item IDs
CPF_NULL_ADDR = 0x0000
CPF_CONNECTED_ADDR = 0x00A1
CPF_CONNECTED_DATA = 0x00B1
CPF_UNCONNECTED_DATA = 0x00B2

# Servicos CIP
CIP_GET_ATTR_ALL = 0x01
CIP_GET_ATTR_SINGLE = 0x0E
CIP_EXECUTE_PCCC = 0x4B
CIP_FORWARD_CLOSE = 0x4E
CIP_UNCONNECTED_SEND = 0x52
CIP_FORWARD_OPEN = 0x54
CIP_LARGE_FORWARD_OPEN = 0x5B


@dataclass
class ClientSession:
    session_handle: int
    ip: str
    port: int
    connected_at: str
    packets: int = 0
    last_activity: str = ""
    # Mapeamento O->T connection ID -> T->O connection ID
    connections: Dict[int, int] = field(default_factory=dict)


def _recv_exact(sock: socket.socket, n: int) -> Optional[bytes]:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def _read_pccc_field(buf: bytes, pos: int) -> Tuple[int, int]:
    """Le um campo de endereco PCCC (1 byte, ou 0xFF seguido de uint16 LE)."""
    if pos >= len(buf):
        raise ValueError("Pacote PCCC truncado ao ler campo de endereco")
    val = buf[pos]
    if val == 0xFF:
        if pos + 3 > len(buf):
            raise ValueError("Pacote PCCC truncado em campo estendido 0xFF")
        return struct.unpack_from("<H", buf, pos + 1)[0], pos + 3
    return val, pos + 1


class EIPPCCCServer:
    """Servidor TCP EtherNet/IP que encapsula comandos PCCC (CIP Service 0x4B)."""

    def __init__(
        self,
        memory: PCCCMemory,
        host: str = "0.0.0.0",
        port: int = 44818,
        plc_name: str = "MicroLogix Simulator",
    ):
        self.memory = memory
        self.host = host
        self.port = port
        self.plc_name = plc_name

        self._sock: Optional[socket.socket] = None
        self._running = False
        self._accept_thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._next_session_handle = 0x00010001
        self._next_conn_id = 0x20000001
        self._clients: Dict[int, ClientSession] = {}
        self._client_sockets: List[socket.socket] = []

    @property
    def bound_port(self) -> int:
        if self._sock:
            return self._sock.getsockname()[1]
        return self.port

    def start(self) -> None:
        if self._running:
            return
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((self.host, self.port))
        self._sock.listen(16)
        self._sock.settimeout(1.0)
        self._running = True

        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            name="eip-pccc-accept",
            daemon=True,
        )
        self._accept_thread.start()
        logger.info("Servidor EtherNet/IP PCCC escutando em %s:%d", self.host, self.bound_port)
        self.memory.add_event("SERVER", "START", f"EtherNet/IP PCCC ativo em {self.host}:{self.bound_port}")

    def stop(self) -> None:
        self._running = False
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        with self._lock:
            for cs in list(self._client_sockets):
                try:
                    cs.close()
                except OSError:
                    pass
            self._client_sockets.clear()
            self._clients.clear()
        logger.info("Servidor EtherNet/IP PCCC encerrado.")

    def get_clients_snapshot(self) -> List[Dict[str, object]]:
        with self._lock:
            return [
                {
                    "session_handle": f"0x{c.session_handle:08X}",
                    "ip": c.ip,
                    "port": c.port,
                    "connected_at": c.connected_at,
                    "last_activity": c.last_activity,
                    "packets": c.packets,
                }
                for c in self._clients.values()
            ]

    def _alloc_session_handle(self) -> int:
        with self._lock:
            h = self._next_session_handle
            self._next_session_handle += 1
            return h

    def _alloc_conn_id(self) -> int:
        with self._lock:
            cid = self._next_conn_id
            self._next_conn_id += 1
            return cid

    def _accept_loop(self) -> None:
        while self._running and self._sock:
            try:
                client_sock, addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            client_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with self._lock:
                self._client_sockets.append(client_sock)

            t = threading.Thread(
                target=self._handle_client,
                args=(client_sock, addr),
                name=f"eip-client-{addr[0]}:{addr[1]}",
                daemon=True,
            )
            t.start()

    def _handle_client(self, sock: socket.socket, addr: Tuple[str, int]) -> None:
        client_label = f"{addr[0]}:{addr[1]}"
        logger.info("Cliente conectado: %s", client_label)
        self.memory.add_event(client_label, "CONNECT", "Nova conexao TCP EtherNet/IP")

        session: Optional[ClientSession] = None
        try:
            sock.settimeout(60.0)
            while self._running:
                try:
                    header = _recv_exact(sock, 24)
                except socket.timeout:
                    continue
                if header is None:
                    break

                cmd, length, req_session, _status, sender_ctx, _options = struct.unpack("<HHII8sI", header)
                payload = b""
                if length > 0:
                    payload_recv = _recv_exact(sock, length)
                    if payload_recv is None:
                        break
                    payload = payload_recv

                now_str = datetime.now().strftime("%H:%M:%S")
                pkt_num = 1
                if session is not None:
                    session.packets += 1
                    session.last_activity = now_str
                    pkt_num = session.packets

                if pkt_num <= 5 or logger.isEnabledFor(logging.DEBUG):
                    logger.info(
                        "[%s] RX #%d cmd=0x%04X len=%d sess=0x%08X payload=%s",
                        client_label, pkt_num, cmd, length, req_session, payload.hex().upper(),
                    )

                if cmd == EIP_REGISTER_SESSION:
                    handle = self._alloc_session_handle()
                    session = ClientSession(
                        session_handle=handle,
                        ip=addr[0],
                        port=addr[1],
                        connected_at=now_str,
                        last_activity=now_str,
                        packets=1,
                    )
                    with self._lock:
                        self._clients[handle] = session
                    logger.info("[%s] RegisterSession -> handle 0x%08X", client_label, handle)
                    self.memory.add_event(client_label, "SESSION", f"RegisterSession 0x{handle:08X}")
                    reply_data = struct.pack("<HH", 1, 0)
                    sock.sendall(self._build_eip_frame(EIP_REGISTER_SESSION, handle, 0, sender_ctx, reply_data))

                elif cmd == EIP_UNREGISTER_SESSION:
                    logger.info("[%s] UnregisterSession", client_label)
                    self.memory.add_event(client_label, "SESSION", "UnregisterSession")
                    break

                elif cmd == EIP_LIST_IDENTITY:
                    local_ip = sock.getsockname()[0]
                    reply_data = self._build_list_identity_payload(local_ip)
                    sock.sendall(self._build_eip_frame(EIP_LIST_IDENTITY, req_session, 0, sender_ctx, reply_data))

                elif cmd == EIP_LIST_SERVICES:
                    reply_data = self._build_list_services_payload()
                    sock.sendall(self._build_eip_frame(EIP_LIST_SERVICES, req_session, 0, sender_ctx, reply_data))

                elif cmd == EIP_LIST_INTERFACES:
                    reply_data = struct.pack("<H", 0)
                    sock.sendall(self._build_eip_frame(EIP_LIST_INTERFACES, req_session, 0, sender_ctx, reply_data))

                elif cmd == EIP_NOP:
                    continue

                elif cmd == EIP_SEND_RR_DATA:
                    active_handle = session.session_handle if session else req_session
                    reply_data = self._handle_send_rr_data(payload, session, client_label)
                    sock.sendall(self._build_eip_frame(EIP_SEND_RR_DATA, active_handle, 0, sender_ctx, reply_data))

                elif cmd == EIP_SEND_UNIT_DATA:
                    active_handle = session.session_handle if session else req_session
                    reply_data = self._handle_send_unit_data(payload, session, client_label)
                    sock.sendall(self._build_eip_frame(EIP_SEND_UNIT_DATA, active_handle, 0, sender_ctx, reply_data))

                else:
                    logger.warning("[%s] Comando EIP nao suportado: 0x%04X", client_label, cmd)
                    sock.sendall(self._build_eip_frame(cmd, req_session, 0x0001, sender_ctx, b""))

        except (ConnectionResetError, BrokenPipeError, OSError):
            pass
        except Exception as exc:
            logger.exception("[%s] Erro na sessao: %s", client_label, exc)
            self.memory.add_event(client_label, "ERROR", str(exc))
        finally:
            if session is not None:
                with self._lock:
                    self._clients.pop(session.session_handle, None)
            with self._lock:
                if sock in self._client_sockets:
                    self._client_sockets.remove(sock)
            try:
                sock.close()
            except OSError:
                pass
            logger.info("Cliente desconectado: %s", client_label)
            self.memory.add_event(client_label, "DISCONNECT", "Conexao TCP encerrada")

    @staticmethod
    def _build_eip_frame(
        cmd: int,
        session_handle: int,
        status: int,
        sender_ctx: bytes,
        data: bytes,
    ) -> bytes:
        header = struct.pack(
            "<HHII8sI",
            cmd,
            len(data),
            session_handle,
            status,
            sender_ctx[:8].ljust(8, b"\x00"),
            0,
        )
        return header + data

    def _build_list_identity_payload(self, local_ip: str) -> bytes:
        try:
            ip_bytes = socket.inet_aton(local_ip)
        except OSError:
            ip_bytes = socket.inet_aton("127.0.0.1")
        name_bytes = self.plc_name.encode("ascii", errors="replace")[:32]
        item_data = (
            struct.pack("<H", 1)                         # Encapsulation protocol version
            + struct.pack(">hH", socket.AF_INET, self.bound_port)
            + ip_bytes
            + b"\x00" * 8
            + struct.pack("<HHHBBHI", 0x0001, 0x000E, 0x0044, 1, 1, 0x0030, 0x12345678)
            + struct.pack("<B", len(name_bytes))
            + name_bytes
            + struct.pack("<B", 0x03)                    # State: Operational
        )
        return struct.pack("<HHH", 1, 0x000C, len(item_data)) + item_data

    @staticmethod
    def _build_list_services_payload() -> bytes:
        item_data = struct.pack("<HH", 1, 0x0120) + b"Communications\x00\x00"
        return struct.pack("<HHH", 1, 0x0100, len(item_data)) + item_data

    @staticmethod
    def _parse_cpf_items(buf: bytes, offset: int) -> List[Tuple[int, bytes]]:
        if offset + 2 > len(buf):
            return []
        count = struct.unpack_from("<H", buf, offset)[0]
        pos = offset + 2
        items: List[Tuple[int, bytes]] = []
        for _ in range(count):
            if pos + 4 > len(buf):
                break
            type_id, item_len = struct.unpack_from("<HH", buf, pos)
            pos += 4
            item_data = buf[pos : pos + item_len]
            pos += item_len
            items.append((type_id, item_data))
        return items

    def _handle_send_rr_data(
        self,
        payload: bytes,
        session: Optional[ClientSession],
        client_label: str,
    ) -> bytes:
        if len(payload) < 8:
            return struct.pack("<IHH", 0, 0, 0)
        items = self._parse_cpf_items(payload, 6)
        cip_req = b""
        for type_id, data in items:
            if type_id == CPF_UNCONNECTED_DATA:
                cip_req = data
                break

        cip_reply = self._handle_cip(cip_req, session, client_label)
        if not cip_req:
            logger.warning("[%s] SendRRData sem item 0x00B2! Items recebidos: %s", client_label, [(hex(t), len(d)) for t, d in items])
        reply = (
            struct.pack("<IH", 0, 0)                     # Interface Handle = 0, Timeout = 0
            + struct.pack("<H", 2)                       # 2 CPF items
            + struct.pack("<HH", CPF_NULL_ADDR, 0)       # Null Address Item
            + struct.pack("<HH", CPF_UNCONNECTED_DATA, len(cip_reply))
            + cip_reply
        )
        if session is None or session.packets <= 5 or logger.isEnabledFor(logging.DEBUG):
            logger.info("[%s] TX SendRRData (%dB): %s", client_label, len(reply), reply.hex().upper())
        return reply

    def _handle_send_unit_data(
        self,
        payload: bytes,
        session: Optional[ClientSession],
        client_label: str,
    ) -> bytes:
        if len(payload) < 8:
            return struct.pack("<IHH", 0, 0, 0)
        items = self._parse_cpf_items(payload, 6)
        conn_id = 0
        seq_num = 0
        cip_req = b""
        for type_id, data in items:
            if type_id == CPF_CONNECTED_ADDR and len(data) >= 4:
                conn_id = struct.unpack_from("<I", data, 0)[0]
            elif type_id == CPF_CONNECTED_DATA and len(data) >= 2:
                seq_num = struct.unpack_from("<H", data, 0)[0]
                cip_req = data[2:]

        cip_reply = self._handle_cip(cip_req, session, client_label)
        reply_conn_id = conn_id
        if session is not None and conn_id in session.connections:
            reply_conn_id = session.connections[conn_id]

        conn_data_payload = struct.pack("<H", seq_num) + cip_reply
        return (
            struct.pack("<IH", 0, 0)
            + struct.pack("<H", 2)
            + struct.pack("<HHI", CPF_CONNECTED_ADDR, 4, reply_conn_id)
            + struct.pack("<HH", CPF_CONNECTED_DATA, len(conn_data_payload))
            + conn_data_payload
        )

    # ------------------------------------------------------------------
    # Camada CIP
    # ------------------------------------------------------------------
    def _handle_cip(
        self,
        cip: bytes,
        session: Optional[ClientSession],
        client_label: str,
    ) -> bytes:
        if len(cip) < 2:
            return struct.pack("<BBBB", 0x80, 0x00, 0x13, 0x00)

        service = cip[0]
        path_words = cip[1]
        data_offset = 2 + path_words * 2
        if data_offset > len(cip):
            return struct.pack("<BBBB", service | 0x80, 0x00, 0x13, 0x00)
        body = cip[data_offset:]

        # 1) Unconnected Send (0x52) -> desempacota mensagem CIP embutida (usado quando ha routing)
        if service == CIP_UNCONNECTED_SEND:
            if len(body) < 4:
                return struct.pack("<BBBB", service | 0x80, 0x00, 0x13, 0x00)
            embedded_len = struct.unpack_from("<H", body, 2)[0]
            embedded_msg = body[4 : 4 + embedded_len]
            return self._handle_cip(embedded_msg, session, client_label)

        # 2) ForwardOpen (0x54) / LargeForwardOpen (0x5B)
        if service in (CIP_FORWARD_OPEN, CIP_LARGE_FORWARD_OPEN):
            return self._handle_forward_open(service, body, session, client_label)

        # 3) ForwardClose (0x4E)
        if service == CIP_FORWARD_CLOSE:
            if len(body) >= 10:
                conn_serial, orig_vendor, orig_serial = struct.unpack_from("<HHI", body, 2)
                return (
                    struct.pack("<BBBB", service | 0x80, 0x00, 0x00, 0x00)
                    + struct.pack("<HHIBB", conn_serial, orig_vendor, orig_serial, 0, 0)
                )
            return struct.pack("<BBBB", service | 0x80, 0x00, 0x00, 0x00)

        # 4) Execute PCCC (0x4B) -> Classe 0x67, Instancia 1
        if service == CIP_EXECUTE_PCCC:
            if len(body) < 1:
                return struct.pack("<BBBB", 0xCB, 0x00, 0x13, 0x00)
            req_id_len = body[0]
            if req_id_len > len(body):
                return struct.pack("<BBBB", 0xCB, 0x00, 0x13, 0x00)
            req_id = body[:req_id_len]
            pccc_req = body[req_id_len:]
            pccc_reply = self._handle_pccc(pccc_req, client_label)
            return struct.pack("<BBBB", 0xCB, 0x00, 0x00, 0x00) + req_id + pccc_reply

        # 5) Get Attributes All (0x01) / Get Attribute Single (0x0E) para Identity Object
        if service == CIP_GET_ATTR_ALL:
            name_bytes = self.plc_name.encode("ascii", errors="replace")[:32]
            attr_data = (
                struct.pack("<HHHBBHI", 0x0001, 0x000E, 0x0044, 1, 1, 0x0030, 0x12345678)
                + struct.pack("<B", len(name_bytes))
                + name_bytes
            )
            return struct.pack("<BBBB", 0x81, 0x00, 0x00, 0x00) + attr_data

        if service == CIP_GET_ATTR_SINGLE:
            return struct.pack("<BBBBH", 0x8E, 0x00, 0x00, 0x00, 0x0001)

        logger.warning("[%s] Servico CIP nao suportado: 0x%02X", client_label, service)
        return struct.pack("<BBBB", service | 0x80, 0x00, 0x08, 0x00)  # Service Not Supported

    def _handle_forward_open(
        self,
        service: int,
        body: bytes,
        session: Optional[ClientSession],
        client_label: str,
    ) -> bytes:
        if len(body) < 34:
            return struct.pack("<BBBB", service | 0x80, 0x00, 0x13, 0x00)

        o_to_t_id, t_to_o_id, conn_serial, orig_vendor, orig_serial = struct.unpack_from("<IIHHI", body, 2)
        o_to_t_rpi = struct.unpack_from("<I", body, 22)[0]
        if service == CIP_LARGE_FORWARD_OPEN and len(body) >= 36:
            t_to_o_rpi = struct.unpack_from("<I", body, 30)[0]
        else:
            t_to_o_rpi = struct.unpack_from("<I", body, 28)[0]

        if o_to_t_id == 0:
            o_to_t_id = self._alloc_conn_id()
        if t_to_o_id == 0:
            t_to_o_id = self._alloc_conn_id()

        if session is not None:
            session.connections[o_to_t_id] = t_to_o_id

        logger.info("[%s] ForwardOpen O->T=0x%08X T->O=0x%08X", client_label, o_to_t_id, t_to_o_id)
        return (
            struct.pack("<BBBB", service | 0x80, 0x00, 0x00, 0x00)
            + struct.pack(
                "<IIHHIIIBB",
                o_to_t_id,
                t_to_o_id,
                conn_serial,
                orig_vendor,
                orig_serial,
                o_to_t_rpi,
                t_to_o_rpi,
                0,
                0,
            )
        )

    # ------------------------------------------------------------------
    # Camada PCCC (DF1 / SLC 500 / MicroLogix)
    # ------------------------------------------------------------------
    def _handle_pccc(self, pccc: bytes, client_label: str) -> bytes:
        if len(pccc) < 4:
            return bytes([0x4F, 0x10, 0x00, 0x00])

        cmd = pccc[0]
        tns = pccc[2:4]
        fnc = pccc[4] if len(pccc) >= 5 else 0x00
        reply_cmd = cmd | 0x40

        try:
            # Comando 0x0F: Protected Typed Logical Read / Write
            if cmd == 0x0F:
                if fnc in (0xA2, 0xA1):
                    # Protected Typed Logical Read (3 ou 2 address fields)
                    byte_size = pccc[5]
                    file_num, pos = _read_pccc_field(pccc, 6)
                    file_type = pccc[pos]
                    pos += 1
                    elem_num, pos = _read_pccc_field(pccc, pos)
                    if fnc == 0xA2 and pos < len(pccc):
                        sub_elem, pos = _read_pccc_field(pccc, pos)
                    else:
                        sub_elem = 0

                    data = self.memory.read_pccc_bytes(
                        file_type_code=file_type,
                        file_num=file_num,
                        elem_num=elem_num,
                        sub_elem=sub_elem,
                        byte_size=byte_size,
                        client_addr=client_label,
                    )
                    logger.debug(
                        "[%s] PCCC READ type=0x%02X file=%d elem=%d sub=%d size=%d",
                        client_label, file_type, file_num, elem_num, sub_elem, byte_size,
                    )
                    return bytes([reply_cmd, 0x00]) + tns + data

                if fnc in (0xAA, 0xA9):
                    # Protected Typed Logical Write (3 ou 2 address fields)
                    byte_size = pccc[5]
                    file_num, pos = _read_pccc_field(pccc, 6)
                    file_type = pccc[pos]
                    pos += 1
                    elem_num, pos = _read_pccc_field(pccc, pos)
                    if fnc == 0xAA:
                        sub_elem, pos = _read_pccc_field(pccc, pos)
                    else:
                        sub_elem = 0

                    data = pccc[pos : pos + byte_size]
                    if len(data) < byte_size:
                        return bytes([reply_cmd, 0x10]) + tns
                    self.memory.write_pccc_bytes(
                        file_type_code=file_type,
                        file_num=file_num,
                        elem_num=elem_num,
                        sub_elem=sub_elem,
                        data=data,
                        client_addr=client_label,
                    )
                    logger.info(
                        "[%s] PCCC WRITE type=0x%02X file=%d elem=%d sub=%d data=%s",
                        client_label, file_type, file_num, elem_num, sub_elem, data.hex().upper(),
                    )
                    return bytes([reply_cmd, 0x00]) + tns

                if fnc == 0xAB:
                    # Protected Typed Logical Write with Mask (3 address fields) -> escrita de BIT!
                    byte_size = pccc[5]
                    file_num, pos = _read_pccc_field(pccc, 6)
                    file_type = pccc[pos]
                    pos += 1
                    elem_num, pos = _read_pccc_field(pccc, pos)
                    sub_elem, pos = _read_pccc_field(pccc, pos)
                    mask = pccc[pos : pos + byte_size]
                    data = pccc[pos + byte_size : pos + 2 * byte_size]
                    if len(mask) < byte_size or len(data) < byte_size:
                        return bytes([reply_cmd, 0x10]) + tns

                    self.memory.write_pccc_masked(
                        file_type_code=file_type,
                        file_num=file_num,
                        elem_num=elem_num,
                        sub_elem=sub_elem,
                        mask=mask,
                        data=data,
                        client_addr=client_label,
                    )
                    logger.info(
                        "[%s] PCCC MASK WRITE type=0x%02X file=%d elem=%d mask=%s data=%s",
                        client_label, file_type, file_num, elem_num, mask.hex().upper(), data.hex().upper(),
                    )
                    return bytes([reply_cmd, 0x00]) + tns

            # Comando 0x06: Diagnostic / Echo
            if cmd == 0x06:
                if fnc == 0x00:
                    return bytes([reply_cmd, 0x00]) + tns + pccc[5:]
                if fnc == 0x03:
                    return bytes([reply_cmd, 0x00]) + tns + bytes(22)

            logger.warning("[%s] PCCC CMD=0x%02X FNC=0x%02X nao suportado", client_label, cmd, fnc)
            return bytes([reply_cmd, 0x10]) + tns  # Illegal command or format

        except KeyError as exc:
            logger.warning("[%s] Erro PCCC: %s", client_label, exc)
            return bytes([reply_cmd, 0xF0]) + tns + bytes([0x04])  # Ext STS: Invalid file type
        except Exception as exc:
            logger.exception("[%s] Erro interno PCCC: %s", client_label, exc)
            return bytes([reply_cmd, 0x10]) + tns
