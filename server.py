"""
Ponto de entrada principal do Simulador CLP Rockwell (EtherNet/IP PCCC).
Executa o servidor EtherNet/IP PCCC (porta 44818) e a Interface Web (porta 8080).
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import time
from pathlib import Path

from eip_pccc_client import PCCCClientManager
from eip_pccc_server import EIPPCCCServer
from pccc_memory import PCCCMemory
from web_ui import WebUIServer, get_local_ipv4_addresses


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Simulador de CLP Rockwell (SLC 500 / MicroLogix) via EtherNet/IP PCCC"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).with_name("tags_config.json"),
        help="Caminho para o arquivo JSON de configuracao de tags",
    )
    parser.add_argument("--eip-port", type=int, default=None, help="Porta TCP EtherNet/IP (padrao: 44818)")
    parser.add_argument("--web-port", type=int, default=None, help="Porta HTTP da interface web (padrao: 8080)")
    parser.add_argument("--verbose", "-v", action="store_true", help="Mostra logs detalhados (inclui cada leitura)")
    args = parser.parse_args()

    setup_logging(args.verbose)

    config_data = {}
    if args.config.exists():
        config_data = json.loads(args.config.read_text(encoding="utf-8"))
    srv_cfg = config_data.get("server", {})

    plc_name = srv_cfg.get("plc_name", "MicroLogix Simulator")
    eip_host = srv_cfg.get("eip_host", "0.0.0.0")
    eip_port = args.eip_port if args.eip_port is not None else int(srv_cfg.get("eip_port", 44818))
    web_host = srv_cfg.get("web_host", "0.0.0.0")
    web_port = args.web_port if args.web_port is not None else int(srv_cfg.get("web_port", 8080))

    memory = PCCCMemory(args.config)
    eip_server = EIPPCCCServer(memory=memory, host=eip_host, port=eip_port, plc_name=plc_name)
    client_manager = PCCCClientManager()
    web_server = WebUIServer(
        memory=memory,
        eip_server=eip_server,
        client_manager=client_manager,
        host=web_host,
        port=web_port,
    )

    try:
        eip_server.start()
    except OSError as exc:
        print(f"\n[ERRO] Nao foi possivel abrir a porta TCP {eip_port} ({exc}).")
        print("Causas mais comuns no Windows:")
        print("  1) O servico RSLinx / FactoryTalk Linx ja esta usando a porta 44818.")
        print("  2) A porta esta em uma faixa reservada pelo Windows/Hyper-V.")
        print("\nSolucao rapida (sem precisar parar o RSLinx):")
        print("  python server.py --eip-port 44819")
        print("  (e informe a porta 44819 no cliente EtherNet/IP)\n")
        sys.exit(1)

    try:
        web_server.start()
    except OSError as exc:
        eip_server.stop()
        print(f"\n[ERRO] Nao foi possivel abrir a porta Web {web_port} ({exc}).")
        print("Tente outra porta com: python server.py --web-port 8081\n")
        sys.exit(1)

    ips = get_local_ipv4_addresses()
    print("\n" + "=" * 68)
    print(f"  {plc_name}")
    print("=" * 68)
    print(f"  EtherNet/IP PCCC (TCP) : porta {eip_server.bound_port}")
    print(f"  Interface Web (HTTP)   : http://localhost:{web_server.bound_port}")
    print("  Modos na Interface Web : Simulador (Servidor) e Cliente (CLP Real)")
    print("  IPs disponiveis na rede (aponte seu CLP ou cliente para um deles):")
    for ip in ips:
        print(f"    -> {ip}:{eip_server.bound_port}   (Web: http://{ip}:{web_server.bound_port})")
    print("-" * 68)
    print("  Pressione Ctrl+C para encerrar.")
    print("=" * 68 + "\n")

    stop_flag = False

    def handle_signal(_sig, _frame):
        nonlocal stop_flag
        stop_flag = True

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    try:
        while not stop_flag:
            time.sleep(0.5)
    finally:
        print("\nEncerrando servidores...")
        web_server.stop()
        eip_server.stop()


if __name__ == "__main__":
    main()
