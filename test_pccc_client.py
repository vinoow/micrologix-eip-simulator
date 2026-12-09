"""
Testes automatizados do Servidor EtherNet/IP PCCC, do Cliente PCCC e da API Web.
"""

from __future__ import annotations

import http.client
import json
import socket
import struct
import time
import unittest
from pathlib import Path

from eip_pccc_client import EIPPCCCClient, PCCCClientManager
from eip_pccc_server import (
    CPF_CONNECTED_ADDR,
    CPF_CONNECTED_DATA,
    CPF_NULL_ADDR,
    CPF_UNCONNECTED_DATA,
    EIP_LIST_IDENTITY,
    EIP_LIST_SERVICES,
    EIP_REGISTER_SESSION,
    EIP_SEND_RR_DATA,
    EIP_SEND_UNIT_DATA,
    EIP_UNREGISTER_SESSION,
    EIPPCCCServer,
)
from pccc_memory import PCCCMemory, decode_slc_string, encode_slc_string, parse_pccc_address
from web_ui import WebUIServer


def recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Conexao fechada inesperadamente")
        buf.extend(chunk)
    return bytes(buf)


def send_eip(
    sock: socket.socket,
    cmd: int,
    session: int,
    data: bytes,
    ctx: bytes = b"TESTCTX1",
) -> tuple[int, int, int, bytes]:
    hdr = struct.pack("<HHII8sI", cmd, len(data), session, 0, ctx, 0)
    sock.sendall(hdr + data)
    if cmd == EIP_UNREGISTER_SESSION:
        return cmd, session, 0, b""
    rhdr = recv_exact(sock, 24)
    rcmd, rlen, rsess, rsts, rctx, _ = struct.unpack("<HHII8sI", rhdr)
    assert rctx == ctx, f"Sender context nao ecoado: {rctx!r} != {ctx!r}"
    rdata = recv_exact(sock, rlen) if rlen > 0 else b""
    return rcmd, rsess, rsts, rdata


def wrap_send_rr(cip_payload: bytes) -> bytes:
    return (
        struct.pack("<IHH", 0, 0, 2)
        + struct.pack("<HH", CPF_NULL_ADDR, 0)
        + struct.pack("<HH", CPF_UNCONNECTED_DATA, len(cip_payload))
        + cip_payload
    )


def unwrap_send_rr(rdata: bytes) -> bytes:
    item_len = struct.unpack_from("<H", rdata, 14)[0]
    return rdata[16 : 16 + item_len]


def build_execute_pccc_cip(pccc_cmd: bytes) -> bytes:
    cip_header = bytes([0x4B, 0x02, 0x20, 0x67, 0x24, 0x01])
    req_id = struct.pack("<BHI", 7, 0x0001, 0x11223344)
    return cip_header + req_id + pccc_cmd


def wrap_unconnected_send(embedded_cip: bytes, route: bytes = b"\x01\x00") -> bytes:
    hdr = bytes([0x52, 0x02, 0x20, 0x06, 0x24, 0x01])
    pad = b"\x00" if len(embedded_cip) % 2 == 1 else b""
    return (
        hdr
        + struct.pack("<BBH", 0x0A, 0xF0, len(embedded_cip))
        + embedded_cip
        + pad
        + struct.pack("<BB", len(route) // 2, 0)
        + route
    )


def parse_execute_pccc_reply(cip_reply: bytes) -> bytes:
    assert cip_reply[0] == 0xCB, f"Esperado 0xCB, recebido 0x{cip_reply[0]:02X}"
    assert cip_reply[2] == 0x00, f"Status CIP erro: 0x{cip_reply[2]:02X}"
    req_id_len = cip_reply[4]
    return cip_reply[4 + req_id_len :]


class TestEIPPCCCServerAndClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cfg_path = Path(__file__).with_name("tags_config.json")
        cls.memory = PCCCMemory(cfg_path)
        cls.eip = EIPPCCCServer(cls.memory, host="127.0.0.1", port=0)
        cls.client_mgr = PCCCClientManager()
        cls.web = WebUIServer(cls.memory, cls.eip, cls.client_mgr, host="127.0.0.1", port=0)
        cls.eip.start()
        cls.web.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.web.stop()
        cls.eip.stop()

    def _connect_raw(self) -> tuple[socket.socket, int]:
        sock = socket.create_connection(("127.0.0.1", self.eip.bound_port), timeout=5.0)
        rcmd, rsess, rsts, _ = send_eip(sock, EIP_REGISTER_SESSION, 0, struct.pack("<HH", 1, 0))
        self.assertEqual(rcmd, EIP_REGISTER_SESSION)
        self.assertEqual(rsts, 0)
        self.assertGreater(rsess, 0)
        return sock, rsess

    def _http_post(self, path: str, body: dict) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.web.bound_port, timeout=5)
        try:
            payload = json.dumps(body).encode("utf-8")
            conn.request("POST", path, body=payload, headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def test_01_list_identity_and_services(self) -> None:
        sock, sess = self._connect_raw()
        try:
            _, _, sts, data = send_eip(sock, EIP_LIST_IDENTITY, sess, b"")
            self.assertEqual(sts, 0)
            self.assertIn(b"MicroLogix", data)

            _, _, sts, data = send_eip(sock, EIP_LIST_SERVICES, sess, b"")
            self.assertEqual(sts, 0)
            self.assertIn(b"Communications", data)
        finally:
            send_eip(sock, EIP_UNREGISTER_SESSION, sess, b"")
            sock.close()

    def test_02_read_write_int_float_long_string_direct(self) -> None:
        sock, sess = self._connect_raw()
        try:
            # Ler N7:0 (valor inicial 1200)
            pccc_read_n7 = bytes([0x0F, 0x00, 0x01, 0x00, 0xA2, 2, 7, 0x89, 0, 0])
            _, _, sts, rdata = send_eip(sock, EIP_SEND_RR_DATA, sess, wrap_send_rr(build_execute_pccc_cip(pccc_read_n7)))
            self.assertEqual(sts, 0)
            pccc_rep = parse_execute_pccc_reply(unwrap_send_rr(rdata))
            self.assertEqual(pccc_rep[:4], bytes([0x4F, 0x00, 0x01, 0x00]))
            self.assertEqual(struct.unpack("<h", pccc_rep[4:6])[0], 1200)

            # Escrever N7:0 = 1750 via Unconnected Send (roteamento CIP 0x52)
            pccc_write_n7 = bytes([0x0F, 0x00, 0x02, 0x00, 0xAA, 2, 7, 0x89, 0, 0]) + struct.pack("<h", 1750)
            cip_uc = wrap_unconnected_send(build_execute_pccc_cip(pccc_write_n7))
            _, _, sts, rdata = send_eip(sock, EIP_SEND_RR_DATA, sess, wrap_send_rr(cip_uc))
            self.assertEqual(sts, 0)
            pccc_rep = parse_execute_pccc_reply(unwrap_send_rr(rdata))
            self.assertEqual(pccc_rep[:4], bytes([0x4F, 0x00, 0x02, 0x00]))
            self.assertEqual(self.memory.get_value_by_address("N7:0"), 1750)

            # Escrever e ler F8:0 = 37.75 (REAL)
            pccc_write_f8 = bytes([0x0F, 0x00, 0x03, 0x00, 0xAA, 4, 8, 0x8A, 0, 0]) + struct.pack("<f", 37.75)
            _, _, sts, rdata = send_eip(sock, EIP_SEND_RR_DATA, sess, wrap_send_rr(build_execute_pccc_cip(pccc_write_f8)))
            self.assertEqual(sts, 0)
            self.assertAlmostEqual(self.memory.get_value_by_address("F8:0"), 37.75, places=4)

            # Escrever e ler L9:0 = 987654 (DINT)
            pccc_write_l9 = bytes([0x0F, 0x00, 0x04, 0x00, 0xAA, 4, 9, 0x91, 0, 0]) + struct.pack("<i", 987654)
            send_eip(sock, EIP_SEND_RR_DATA, sess, wrap_send_rr(build_execute_pccc_cip(pccc_write_l9)))
            self.assertEqual(self.memory.get_value_by_address("L9:0"), 987654)

            # Escrever e ler ST10:0 = "OLA ROCKWELL" (STRING 84 bytes)
            st_bytes = encode_slc_string("OLA ROCKWELL")
            pccc_write_st = bytes([0x0F, 0x00, 0x05, 0x00, 0xAA, 84, 10, 0x8D, 0, 0]) + st_bytes
            send_eip(sock, EIP_SEND_RR_DATA, sess, wrap_send_rr(build_execute_pccc_cip(pccc_write_st)))
            self.assertEqual(self.memory.get_value_by_address("ST10:0"), "OLA ROCKWELL")

            pccc_read_st = bytes([0x0F, 0x00, 0x06, 0x00, 0xA2, 84, 10, 0x8D, 0, 0])
            _, _, sts, rdata = send_eip(sock, EIP_SEND_RR_DATA, sess, wrap_send_rr(build_execute_pccc_cip(pccc_read_st)))
            pccc_rep = parse_execute_pccc_reply(unwrap_send_rr(rdata))
            self.assertEqual(decode_slc_string(pccc_rep[4:]), "OLA ROCKWELL")
        finally:
            send_eip(sock, EIP_UNREGISTER_SESSION, sess, b"")
            sock.close()

    def test_03_masked_bit_write_0xab(self) -> None:
        sock, sess = self._connect_raw()
        try:
            self.assertTrue(self.memory.get_value_by_address("B3:0/2"))
            self.assertFalse(self.memory.get_value_by_address("B3:0/0"))

            pccc_mask = (
                bytes([0x0F, 0x00, 0x07, 0x00, 0xAB, 2, 3, 0x85, 0, 0])
                + struct.pack("<HH", 0x0001, 0x0001)
            )
            _, _, sts, rdata = send_eip(sock, EIP_SEND_RR_DATA, sess, wrap_send_rr(build_execute_pccc_cip(pccc_mask)))
            self.assertEqual(sts, 0)
            pccc_rep = parse_execute_pccc_reply(unwrap_send_rr(rdata))
            self.assertEqual(pccc_rep[:4], bytes([0x4F, 0x00, 0x07, 0x00]))

            self.assertTrue(self.memory.get_value_by_address("B3:0/0"))
            self.assertTrue(self.memory.get_value_by_address("B3:0/2"))
        finally:
            send_eip(sock, EIP_UNREGISTER_SESSION, sess, b"")
            sock.close()

    def test_04_forward_open_and_send_unit_data(self) -> None:
        sock, sess = self._connect_raw()
        try:
            fo_body = struct.pack(
                "<BBIIHHIB3sIHIIHBB",
                0x0A, 0xF0, 0, 0x30000001, 1, 1, 0x12345678,
                0, b"\x00\x00\x00", 2000000, 0x43F8, 2000000, 0x43F8, 0xA3, 0, 0,
            )
            fo_cip = bytes([0x54, 0x02, 0x20, 0x06, 0x24, 0x01]) + fo_body
            _, _, sts, rdata = send_eip(sock, EIP_SEND_RR_DATA, sess, wrap_send_rr(fo_cip))
            self.assertEqual(sts, 0)
            fo_rep = unwrap_send_rr(rdata)
            self.assertEqual(fo_rep[0], 0xD4)
            self.assertEqual(fo_rep[2], 0x00)
            o_to_t_id, t_to_o_id = struct.unpack_from("<II", fo_rep, 4)
            self.assertGreater(o_to_t_id, 0)
            self.assertEqual(t_to_o_id, 0x30000001)

            pccc_read = bytes([0x0F, 0x00, 0x09, 0x00, 0xA2, 2, 7, 0x89, 1, 0])
            cip_pccc = build_execute_pccc_cip(pccc_read)
            unit_payload = (
                struct.pack("<IHH", 0, 0, 2)
                + struct.pack("<HHI", CPF_CONNECTED_ADDR, 4, o_to_t_id)
                + struct.pack("<HHH", CPF_CONNECTED_DATA, 2 + len(cip_pccc), 1)
                + cip_pccc
            )
            _, _, sts, rdata = send_eip(sock, EIP_SEND_UNIT_DATA, sess, unit_payload)
            self.assertEqual(sts, 0)
            cip_rep = rdata[22:]
            pccc_rep = parse_execute_pccc_reply(cip_rep)
            self.assertEqual(struct.unpack("<h", pccc_rep[4:6])[0], 42)
        finally:
            send_eip(sock, EIP_UNREGISTER_SESSION, sess, b"")
            sock.close()

    def test_05_pccc_address_parser_extended_formats(self) -> None:
        # Formatos comuns do RSLogix 500 (MicroLogix 1100 / SLC 500)
        self.assertEqual(parse_pccc_address("C5:0.ACC"), ("C", 5, 0, 2, None))
        self.assertEqual(parse_pccc_address("C5:0/DN"), ("C", 5, 0, 0, 13))
        self.assertEqual(parse_pccc_address("T4:0/DN"), ("T", 4, 0, 0, 13))
        self.assertEqual(parse_pccc_address("T4:0/TT"), ("T", 4, 0, 0, 14))
        self.assertEqual(parse_pccc_address("I:0/2"), ("I", 1, 0, 0, 2))
        self.assertEqual(parse_pccc_address("O:0/3"), ("O", 0, 0, 0, 3))

    def test_06_eip_pccc_client_direct_and_routed(self) -> None:
        with EIPPCCCClient("127.0.0.1", port=self.eip.bound_port) as plc:
            self.assertTrue(plc.connected)
            self.assertIsNotNone(plc.identity)
            self.assertIn("MicroLogix", plc.identity["product_name"])

            # INT, REAL, DINT, STRING, BOOL, Counter ACC e Bit DN, Entrada/Saida
            self.assertEqual(plc.write("N7:5", 321), 321)
            self.assertEqual(plc.read("N7:5"), 321)

            self.assertAlmostEqual(plc.write("F8:2", 77.25), 77.25, places=4)
            self.assertAlmostEqual(plc.read("F8:2"), 77.25, places=4)

            self.assertEqual(plc.write("L9:1", 250000), 250000)
            self.assertEqual(plc.read("L9:1"), 250000)

            self.assertEqual(plc.write("ST10:1", "MICROLOGIX 1100B"), "MICROLOGIX 1100B")
            self.assertEqual(plc.read("ST10:1"), "MICROLOGIX 1100B")

            self.assertEqual(plc.write("C5:0.ACC", 18), 18)
            self.assertEqual(plc.read("C5:0.ACC"), 18)

            self.assertTrue(plc.write("C5:0/DN", True))
            self.assertTrue(plc.read("C5:0/DN"))

            self.assertTrue(plc.write("O:0/1", True))
            self.assertTrue(plc.read("O:0/1"))

        # Tambem valida modo roteado (Unconnected Send 0x52 com slot=0)
        with EIPPCCCClient("127.0.0.1", port=self.eip.bound_port, route_slot=0) as plc_routed:
            self.assertEqual(plc_routed.read("C5:0.ACC"), 18)
            self.assertEqual(plc_routed.write("N7:5", 654), 654)
            self.assertEqual(plc_routed.read("N7:5"), 654)

    def test_07_web_ui_server_and_client_api(self) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.web.bound_port, timeout=5)
        try:
            conn.request("GET", "/")
            resp = conn.getresponse()
            html = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIn("Simulador", html)
            self.assertIn("Cliente (CLP Real)", html)
            self.assertNotIn("node-red", html.lower())
            self.assertNotIn("nodered", html.lower())

            conn.request("GET", "/api/state")
            resp = conn.getresponse()
            state = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 200)
            self.assertGreaterEqual(len(state["tags"]), 10)
            self.assertIn("client", state)
        finally:
            conn.close()

        # Escrita local na memoria do servidor via Web API
        sts, res = self._http_post("/api/write", {"address": "N7:2", "value": 99})
        self.assertEqual(sts, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(res["value"], 99)
        self.assertEqual(self.memory.get_value_by_address("N7:2"), 99)

        # Conectar Cliente Web API ao proprio servidor local
        sts, res = self._http_post(
            "/api/client/connect",
            {"host": "127.0.0.1", "port": self.eip.bound_port, "poll_interval_ms": 150},
        )
        self.assertEqual(sts, 200)
        self.assertTrue(res["client"]["connected"])

        try:
            # Escrita e leitura pelo cliente via API Web
            sts, res = self._http_post("/api/client/write", {"address": "C5:0.ACC", "value": 47})
            self.assertEqual(sts, 200)
            self.assertEqual(res["value"], 47)

            sts, res = self._http_post("/api/client/read", {"address": "C5:0.ACC"})
            self.assertEqual(sts, 200)
            self.assertEqual(res["value"], 47)

            # Aguarda um ciclo de polling e confere watchlist atualizada
            time.sleep(0.25)
            conn = http.client.HTTPConnection("127.0.0.1", self.web.bound_port, timeout=5)
            try:
                conn.request("GET", "/api/client/state")
                resp = conn.getresponse()
                cli_state = json.loads(resp.read().decode("utf-8"))
            finally:
                conn.close()

            c5_items = [w for w in cli_state["watchlist"] if w["address"] == "C5:0.ACC"]
            self.assertEqual(len(c5_items), 1)
            self.assertEqual(c5_items[0]["value"], 47)
            self.assertGreaterEqual(cli_state["stats"]["reads"], 1)
        finally:
            sts, res = self._http_post("/api/client/disconnect", {})
            self.assertEqual(sts, 200)
            self.assertFalse(res["client"]["connected"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
