"""
Gerenciador de memoria de tabelas de dados PCCC (SLC 500 / MicroLogix).
Suporta arquivos O, I, S, B, T, C, R, N, F, ST, A e L com acesso thread-safe.
"""

from __future__ import annotations

import json
import re
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


# Mapeamento oficial de codigos de tipo de arquivo PCCC (SLC 500 / MicroLogix)
FILE_TYPE_CODE_TO_LETTER: Dict[int, str] = {
    0x84: "S",   # Status (16-bit)
    0x85: "B",   # Bit (16-bit words)
    0x86: "T",   # Timer (3 x 16-bit: CTL, PRE, ACC)
    0x87: "C",   # Counter (3 x 16-bit: CTL, PRE, ACC)
    0x88: "R",   # Control (3 x 16-bit: CTL, LEN, POS)
    0x89: "N",   # Integer (16-bit signed)
    0x8A: "F",   # Float (32-bit IEEE 754)
    0x8B: "O",   # Output (16-bit words)
    0x8C: "I",   # Input (16-bit words)
    0x8D: "ST",  # String (2-byte len + 82 chars = 84 bytes)
    0x8E: "A",   # ASCII (16-bit)
    0x91: "L",   # Long / DINT (32-bit signed)
}

FILE_TYPE_LETTER_TO_CODE: Dict[str, int] = {
    v: k for k, v in FILE_TYPE_CODE_TO_LETTER.items()
}

# Tamanho em bytes de cada elemento por tipo de arquivo
FILE_ELEMENT_BYTES: Dict[str, int] = {
    "O": 2,
    "I": 2,
    "S": 2,
    "B": 2,
    "T": 6,
    "C": 6,
    "R": 6,
    "N": 2,
    "F": 4,
    "ST": 84,
    "A": 2,
    "L": 4,
}

# Tipos cujo sub-elemento endereca palavras de 16 bits (2 bytes)
WORD_SUBELEMENT_TYPES = {"T", "C", "R", "ST"}

# Numeros de arquivo padrao SLC 500 / MicroLogix quando omitidos (ex: I:0/0 -> I1:0/0)
DEFAULT_FILE_NUMBERS: Dict[str, int] = {
    "O": 0,
    "I": 1,
    "S": 2,
    "B": 3,
    "T": 4,
    "C": 5,
    "R": 6,
    "N": 7,
    "F": 8,
}

ADDR_REGEX = re.compile(
    r"^(ST|[OISBTCRNFAL])(\d*):(\d+)(?:/(\d+|[A-Za-z]+)|\.([A-Za-z]+))?$",
    re.IGNORECASE,
)

# Sub-elementos nomeados para Timers / Counters
NAMED_SUBELEMENTS: Dict[str, Dict[str, Tuple[int, Optional[int]]]] = {
    "T": {"CTL": (0, None), "PRE": (1, None), "ACC": (2, None), "EN": (0, 15), "TT": (0, 14), "DN": (0, 13)},
    "C": {"CTL": (0, None), "PRE": (1, None), "ACC": (2, None), "CU": (0, 15), "CD": (0, 14), "DN": (0, 13), "OV": (0, 12), "UN": (0, 11)},
    "R": {"CTL": (0, None), "LEN": (1, None), "POS": (2, None)},
}


@dataclass
class TagDefinition:
    name: str
    address: str
    file_letter: str
    file_num: int
    elem_num: int
    bit_num: Optional[int] = None
    sub_elem: int = 0
    description: str = ""
    last_updated: str = ""
    last_source: str = "INIT"


def encode_slc_string(text: str) -> bytes:
    """Codifica string no formato SLC/MicroLogix ST (84 bytes: uint16 len + 82 chars com swap de pares)."""
    raw = text.encode("ascii", errors="replace")[:82]
    length = len(raw)
    padded = raw.ljust(82, b"\x00")
    swapped = bytearray(82)
    for i in range(0, 82, 2):
        swapped[i] = padded[i + 1]
        swapped[i + 1] = padded[i]
    return struct.pack("<H", length) + bytes(swapped)


def decode_slc_string(data: bytes) -> str:
    """Decodifica string do formato SLC/MicroLogix ST (84 bytes)."""
    if len(data) < 2:
        return ""
    length = struct.unpack_from("<H", data, 0)[0]
    length = min(length, 82, max(0, len(data) - 2))
    body = data[2 : 2 + 82].ljust(82, b"\x00")
    unswapped = bytearray(82)
    for i in range(0, 82, 2):
        unswapped[i] = body[i + 1]
        unswapped[i + 1] = body[i]
    return unswapped[:length].decode("ascii", errors="replace")


def parse_pccc_address(address: str) -> Tuple[str, int, int, int, Optional[int]]:
    """
    Faz parse de um endereco PCCC como 'B3:0/2', 'N7:0', 'F8:1', 'L9:0', 'ST10:0',
    'T4:0.ACC', 'C5:0/DN', 'I:0/0' ou 'O:0/0'.
    Retorna: (file_letter, file_num, elem_num, sub_elem, bit_num)
    """
    clean = address.strip().upper()
    m = ADDR_REGEX.match(clean)
    if not m:
        raise ValueError(f"Endereco PCCC invalido: '{address}'")
    letter = m.group(1).upper()
    file_num_str = m.group(2)
    if file_num_str:
        file_num = int(file_num_str)
    elif letter in DEFAULT_FILE_NUMBERS:
        file_num = DEFAULT_FILE_NUMBERS[letter]
    else:
        raise ValueError(f"Informe o numero do arquivo para '{letter}' (ex: {letter}9:0)")
    elem_num = int(m.group(3))
    slash_str = m.group(4)
    dot_str = m.group(5)

    sub_elem = 0
    bit_num: Optional[int] = None

    if slash_str is not None:
        if slash_str.isdigit():
            bit_num = int(slash_str)
            if bit_num < 0 or bit_num > 15:
                # Permite enderecamento linear de bits tipo B3:0/16 -> B3:1/0
                elem_num += bit_num // 16
                bit_num = bit_num % 16
        else:
            field_upper = slash_str.upper()
            if letter in NAMED_SUBELEMENTS and field_upper in NAMED_SUBELEMENTS[letter]:
                sub_elem, bit_num = NAMED_SUBELEMENTS[letter][field_upper]
            else:
                raise ValueError(f"Sub-elemento desconhecido '{slash_str}' para arquivo '{letter}'")
    elif dot_str is not None:
        field_upper = dot_str.upper()
        if letter in NAMED_SUBELEMENTS and field_upper in NAMED_SUBELEMENTS[letter]:
            sub_elem, bit_num = NAMED_SUBELEMENTS[letter][field_upper]
        else:
            raise ValueError(f"Sub-elemento desconhecido '{dot_str}' para arquivo '{letter}'")

    return letter, file_num, elem_num, sub_elem, bit_num


def infer_pccc_data_type(address: str) -> str:
    """Infere o tipo de dado amigavel (BOOL, INT, REAL, DINT, STRING, WORD) a partir do endereco PCCC."""
    letter, _file_num, _elem_num, sub_elem, bit_num = parse_pccc_address(address)
    if bit_num is not None:
        return "BOOL"
    if letter in ("T", "C", "R") and sub_elem in (1, 2):
        return "INT"
    return {
        "N": "INT",
        "B": "WORD",
        "F": "REAL",
        "L": "DINT",
        "ST": "STRING",
        "O": "WORD",
        "I": "WORD",
        "S": "INT",
        "T": "TIMER",
        "C": "COUNTER",
        "R": "CONTROL",
        "A": "ASCII",
    }.get(letter, letter)


class PCCCMemory:
    """Banco de memoria PCCC thread-safe com suporte a tags nomeadas e log de eventos."""

    def __init__(self, config_path: Optional[Path] = None):
        self._lock = threading.RLock()
        # Chave: (file_letter, file_num) -> bytearray
        self._files: Dict[Tuple[str, int], bytearray] = {}
        self._tags: List[TagDefinition] = []
        self._events: deque = deque(maxlen=250)
        self._config_path = config_path
        self._raw_config: Dict[str, Any] = {}
        self.stats = {
            "reads": 0,
            "writes": 0,
            "masked_writes": 0,
            "errors": 0,
        }

        if config_path is not None and config_path.exists():
            self.load_config(config_path)
        else:
            self._init_defaults()

    def _init_defaults(self) -> None:
        for letter, num, count in [
            ("O", 0, 10),
            ("I", 1, 10),
            ("B", 3, 10),
            ("T", 4, 10),
            ("C", 5, 10),
            ("N", 7, 20),
            ("F", 8, 10),
            ("L", 9, 10),
            ("ST", 10, 5),
        ]:
            self.ensure_file(letter, num, count)

    def load_config(self, config_path: Path) -> None:
        with self._lock:
            self._config_path = config_path
            data = json.loads(config_path.read_text(encoding="utf-8"))
            self._raw_config = data

            for _key, fcfg in data.get("files", {}).items():
                letter = str(fcfg["type"]).upper()
                # Extrai numero do nome da chave (ex: "N7" -> 7, "ST10" -> 10)
                num_match = re.search(r"(\d+)$", _key)
                if not num_match:
                    continue
                file_num = int(num_match.group(1))
                size = int(fcfg.get("size", 10))
                self.ensure_file(letter, file_num, size)

            self._tags.clear()
            for tcfg in data.get("tags", []):
                addr = tcfg["address"]
                letter, file_num, elem_num, sub_elem, bit_num = parse_pccc_address(addr)
                self.ensure_file(letter, file_num, elem_num + 1)
                tag = TagDefinition(
                    name=tcfg["name"],
                    address=addr.upper(),
                    file_letter=letter,
                    file_num=file_num,
                    elem_num=elem_num,
                    bit_num=bit_num,
                    sub_elem=sub_elem,
                    description=tcfg.get("description", ""),
                    last_updated=self._now_str(),
                    last_source="INIT",
                )
                self._tags.append(tag)
                if "initial_value" in tcfg:
                    self.set_value_by_address(addr, tcfg["initial_value"], source="INIT", log_event=False)

    def save_config(self) -> Optional[Path]:
        """Persiste os valores atuais das tags no tags_config.json."""
        if not self._config_path:
            return None
        with self._lock:
            cfg = dict(self._raw_config)
            tag_list = []
            for tag in self._tags:
                tag_list.append(
                    {
                        "name": tag.name,
                        "address": tag.address,
                        "description": tag.description,
                        "initial_value": self.get_value_by_address(tag.address),
                    }
                )
            cfg["tags"] = tag_list
            self._config_path.write_text(
                json.dumps(cfg, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            self._raw_config = cfg
            self.add_event("SYSTEM", "CONFIG", "Valores salvos em tags_config.json")
            return self._config_path

    @staticmethod
    def _now_str() -> str:
        return datetime.now().strftime("%H:%M:%S.%f")[:-3]

    def add_event(self, source: str, action: str, detail: str) -> None:
        entry = {
            "time": self._now_str(),
            "source": source,
            "action": action,
            "detail": detail,
        }
        with self._lock:
            self._events.appendleft(entry)

    def get_events(self, limit: int = 80) -> List[Dict[str, str]]:
        with self._lock:
            return list(self._events)[:limit]

    def ensure_file(self, letter: str, file_num: int, min_elements: int) -> bytearray:
        letter = letter.upper()
        elem_bytes = FILE_ELEMENT_BYTES.get(letter, 2)
        needed_bytes = max(1, min_elements) * elem_bytes
        key = (letter, file_num)
        with self._lock:
            buf = self._files.get(key)
            if buf is None:
                buf = bytearray(needed_bytes)
                self._files[key] = buf
            elif len(buf) < needed_bytes:
                buf.extend(b"\x00" * (needed_bytes - len(buf)))
            return buf

    def _compute_offset(self, letter: str, elem_num: int, sub_elem: int) -> int:
        elem_bytes = FILE_ELEMENT_BYTES.get(letter, 2)
        if letter in WORD_SUBELEMENT_TYPES:
            return elem_num * elem_bytes + sub_elem * 2
        return elem_num * elem_bytes + sub_elem

    def _touch_matching_tags(
        self,
        letter: str,
        file_num: int,
        start_offset: int,
        byte_size: int,
        source: str,
    ) -> None:
        end_offset = start_offset + byte_size
        now = self._now_str()
        for tag in self._tags:
            if tag.file_letter == letter and tag.file_num == file_num:
                t_off = self._compute_offset(letter, tag.elem_num, tag.sub_elem)
                t_len = FILE_ELEMENT_BYTES.get(letter, 2)
                if t_off < end_offset and (t_off + t_len) > start_offset:
                    tag.last_updated = now
                    tag.last_source = source

    # ------------------------------------------------------------------
    # Operacoes de baixo nivel usadas pelo servidor PCCC (bytes brutos)
    # ------------------------------------------------------------------
    def read_pccc_bytes(
        self,
        file_type_code: int,
        file_num: int,
        elem_num: int,
        sub_elem: int,
        byte_size: int,
        client_addr: str = "PCCC",
    ) -> bytes:
        letter = FILE_TYPE_CODE_TO_LETTER.get(file_type_code)
        if letter is None:
            with self._lock:
                self.stats["errors"] += 1
            raise KeyError(f"Tipo de arquivo PCCC nao suportado: 0x{file_type_code:02X}")

        with self._lock:
            offset = self._compute_offset(letter, elem_num, sub_elem)
            elem_bytes = FILE_ELEMENT_BYTES.get(letter, 2)
            min_elems = ((offset + byte_size + elem_bytes - 1) // elem_bytes)
            buf = self.ensure_file(letter, file_num, min_elems)
            data = bytes(buf[offset : offset + byte_size])
            self.stats["reads"] += 1

        preview = self._format_preview(letter, data)
        addr_str = f"{letter}{file_num}:{elem_num}" + (f".{sub_elem}" if sub_elem else "")
        self.add_event(client_addr, "READ", f"{addr_str} ({byte_size}B) -> {preview}")
        return data

    def write_pccc_bytes(
        self,
        file_type_code: int,
        file_num: int,
        elem_num: int,
        sub_elem: int,
        data: bytes,
        client_addr: str = "PCCC",
    ) -> None:
        letter = FILE_TYPE_CODE_TO_LETTER.get(file_type_code)
        if letter is None:
            with self._lock:
                self.stats["errors"] += 1
            raise KeyError(f"Tipo de arquivo PCCC nao suportado: 0x{file_type_code:02X}")

        with self._lock:
            offset = self._compute_offset(letter, elem_num, sub_elem)
            elem_bytes = FILE_ELEMENT_BYTES.get(letter, 2)
            min_elems = ((offset + len(data) + elem_bytes - 1) // elem_bytes)
            buf = self.ensure_file(letter, file_num, min_elems)
            buf[offset : offset + len(data)] = data
            self.stats["writes"] += 1
            self._touch_matching_tags(letter, file_num, offset, len(data), client_addr)

        preview = self._format_preview(letter, data)
        addr_str = f"{letter}{file_num}:{elem_num}" + (f".{sub_elem}" if sub_elem else "")
        self.add_event(client_addr, "WRITE", f"{addr_str} ({len(data)}B) <- {preview}")

    def write_pccc_masked(
        self,
        file_type_code: int,
        file_num: int,
        elem_num: int,
        sub_elem: int,
        mask: bytes,
        data: bytes,
        client_addr: str = "PCCC",
    ) -> None:
        letter = FILE_TYPE_CODE_TO_LETTER.get(file_type_code)
        if letter is None:
            with self._lock:
                self.stats["errors"] += 1
            raise KeyError(f"Tipo de arquivo PCCC nao suportado: 0x{file_type_code:02X}")
        if len(mask) != len(data):
            raise ValueError("Tamanho de mascara diferente do tamanho de dados")

        with self._lock:
            offset = self._compute_offset(letter, elem_num, sub_elem)
            elem_bytes = FILE_ELEMENT_BYTES.get(letter, 2)
            min_elems = ((offset + len(data) + elem_bytes - 1) // elem_bytes)
            buf = self.ensure_file(letter, file_num, min_elems)
            for i in range(len(data)):
                old_val = buf[offset + i]
                buf[offset + i] = (old_val & (~mask[i] & 0xFF)) | (data[i] & mask[i])
            result_bytes = bytes(buf[offset : offset + len(data)])
            self.stats["masked_writes"] += 1
            self._touch_matching_tags(letter, file_num, offset, len(data), client_addr)

        addr_str = f"{letter}{file_num}:{elem_num}"
        mask_hex = mask.hex().upper()
        res_preview = self._format_preview(letter, result_bytes)
        self.add_event(client_addr, "MASK_WRITE", f"{addr_str} mask=0x{mask_hex} -> {res_preview}")

    @staticmethod
    def _format_preview(letter: str, data: bytes) -> str:
        try:
            if letter == "F" and len(data) >= 4 and len(data) % 4 == 0:
                vals = [round(struct.unpack_from("<f", data, i)[0], 4) for i in range(0, len(data), 4)]
                return str(vals[0] if len(vals) == 1 else vals)
            if letter == "L" and len(data) >= 4 and len(data) % 4 == 0:
                vals = [struct.unpack_from("<i", data, i)[0] for i in range(0, len(data), 4)]
                return str(vals[0] if len(vals) == 1 else vals)
            if letter in ("N", "S", "O", "I") and len(data) >= 2 and len(data) % 2 == 0:
                vals = [struct.unpack_from("<h", data, i)[0] for i in range(0, len(data), 2)]
                return str(vals[0] if len(vals) == 1 else vals)
            if letter == "B" and len(data) == 2:
                word = struct.unpack_from("<H", data, 0)[0]
                return f"0x{word:04X} (0b{word:016b})"
            if letter == "ST" and len(data) >= 84:
                return repr(decode_slc_string(data[:84]))
        except Exception:
            pass
        return f"0x{data.hex().upper()}"

    # ------------------------------------------------------------------
    # Operacoes de alto nivel (Web UI / Config / Testes)
    # ------------------------------------------------------------------
    def get_value_by_address(self, address: str) -> Any:
        letter, file_num, elem_num, sub_elem, bit_num = parse_pccc_address(address)
        with self._lock:
            buf = self.ensure_file(letter, file_num, elem_num + 1)
            offset = self._compute_offset(letter, elem_num, sub_elem)

            if bit_num is not None:
                word = struct.unpack_from("<H", buf, offset)[0]
                return bool((word >> bit_num) & 1)
            if letter in ("N", "O", "I", "S", "B", "T", "C", "R"):
                return struct.unpack_from("<h", buf, offset)[0]
            if letter == "F":
                return round(struct.unpack_from("<f", buf, offset)[0], 6)
            if letter == "L":
                return struct.unpack_from("<i", buf, offset)[0]
            if letter == "ST":
                return decode_slc_string(bytes(buf[offset : offset + 84]))
            return buf[offset : offset + 2].hex()

    def set_value_by_address(
        self,
        address: str,
        value: Any,
        source: str = "WEB",
        log_event: bool = True,
    ) -> Any:
        letter, file_num, elem_num, sub_elem, bit_num = parse_pccc_address(address)
        with self._lock:
            buf = self.ensure_file(letter, file_num, elem_num + 1)
            offset = self._compute_offset(letter, elem_num, sub_elem)

            if bit_num is not None:
                if isinstance(value, str):
                    bval = value.strip().lower() in ("1", "true", "on", "sim", "yes")
                else:
                    bval = bool(value)
                word = struct.unpack_from("<H", buf, offset)[0]
                if bval:
                    word |= 1 << bit_num
                else:
                    word &= ~(1 << bit_num) & 0xFFFF
                struct.pack_into("<H", buf, offset, word)
                stored = bval
                byte_len = 2
            elif letter in ("N", "O", "I", "S", "B", "T", "C", "R"):
                ival = int(float(value))
                ival = max(-32768, min(32767, ival))
                struct.pack_into("<h", buf, offset, ival)
                stored = ival
                byte_len = 2
            elif letter == "F":
                fval = float(value)
                struct.pack_into("<f", buf, offset, fval)
                stored = round(struct.unpack_from("<f", buf, offset)[0], 6)
                byte_len = 4
            elif letter == "L":
                lval = int(float(value))
                lval = max(-2147483648, min(2147483647, lval))
                struct.pack_into("<i", buf, offset, lval)
                stored = lval
                byte_len = 4
            elif letter == "ST":
                sval = str(value)[:82]
                buf[offset : offset + 84] = encode_slc_string(sval)
                stored = sval
                byte_len = 84
            else:
                raise ValueError(f"Tipo de arquivo nao suportado para escrita: {letter}")

            self._touch_matching_tags(letter, file_num, offset, byte_len, source)

        if log_event:
            self.add_event(source, "FORCE", f"{address.upper()} <- {stored!r}")
        return stored

    def get_tags_snapshot(self) -> List[Dict[str, Any]]:
        with self._lock:
            result = []
            for tag in self._tags:
                val = self.get_value_by_address(tag.address)
                data_type = infer_pccc_data_type(tag.address)
                result.append(
                    {
                        "name": tag.name,
                        "address": tag.address,
                        "type": data_type,
                        "file": f"{tag.file_letter}{tag.file_num}",
                        "value": val,
                        "description": tag.description,
                        "last_updated": tag.last_updated,
                        "last_source": tag.last_source,
                    }
                )
            return result

    def add_tag(self, name: str, address: str, description: str = "", initial_value: Any = None) -> Dict[str, Any]:
        letter, file_num, elem_num, sub_elem, bit_num = parse_pccc_address(address)
        norm_addr = address.strip().upper()
        with self._lock:
            self.ensure_file(letter, file_num, elem_num + 1)
            for t in self._tags:
                if t.address == norm_addr:
                    t.name = name
                    t.description = description
                    break
            else:
                self._tags.append(
                    TagDefinition(
                        name=name,
                        address=norm_addr,
                        file_letter=letter,
                        file_num=file_num,
                        elem_num=elem_num,
                        bit_num=bit_num,
                        sub_elem=sub_elem,
                        description=description,
                        last_updated=self._now_str(),
                        last_source="WEB",
                    )
                )
            if initial_value is not None:
                self.set_value_by_address(norm_addr, initial_value, source="WEB", log_event=True)
            else:
                self.add_event("WEB", "ADD_TAG", f"{name} ({norm_addr})")
            return {
                "name": name,
                "address": norm_addr,
                "value": self.get_value_by_address(norm_addr),
            }

    def remove_tag(self, address: str) -> bool:
        norm_addr = address.strip().upper()
        with self._lock:
            before = len(self._tags)
            self._tags = [t for t in self._tags if t.address != norm_addr]
            removed = len(self._tags) < before
            if removed:
                self.add_event("WEB", "DEL_TAG", f"Removida tag {norm_addr}")
            return removed
