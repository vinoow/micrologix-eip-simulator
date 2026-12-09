"""
Interface Web local v2 (HTTP) para monitoramento/forçamento do Simulador (Servidor PCCC)
e comunicação ativa com CLPs Rockwell reais (Cliente PCCC).
Design refinado com alternância de tema Escuro / Claro, busca de tags, mini-gráficos
em tempo real, log completo e referência interativa de endereços PCCC.
Sem dependências externas (usa apenas biblioteca padrão Python + HTML/CSS/JS embutido).
"""

from __future__ import annotations

import json
import logging
import socket
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional

from eip_pccc_client import PCCCClientManager
from eip_pccc_server import EIPPCCCServer
from pccc_memory import PCCCMemory

logger = logging.getLogger("web_ui_v2")


def get_local_ipv4_addresses() -> List[str]:
    ips = set()
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                ips.add(ip)
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    result = sorted(ips)
    if not result:
        result.append("127.0.0.1")
    return result


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="pt-BR" data-theme="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>PCCC Studio — Simulador &amp; Cliente CLP Rockwell</title>
  <style>
    :root {
      --font: "Inter", "Segoe UI Variable Text", "Segoe UI", -apple-system, BlinkMacSystemFont, system-ui, sans-serif;
      --mono: "JetBrains Mono", "Cascadia Code", "Cascadia Mono", Consolas, "Courier New", monospace;
      --r: 10px;
      --r-sm: 8px;
    }

    [data-theme="dark"] {
      --bg: #0b0d12;
      --surface: #12151c;
      --surface-2: #181c25;
      --surface-3: #1e2330;
      --line: rgba(255, 255, 255, .07);
      --line-2: rgba(255, 255, 255, .13);
      --text: #e7e9ee;
      --text-2: #9aa1b0;
      --text-3: #636b7c;
      --accent: #7c8cff;
      --accent-soft: rgba(124, 140, 255, .13);
      --sky: #38bdf8;
      --sky-soft: rgba(56, 189, 248, .12);
      --ok: #3ecf8e;
      --ok-soft: rgba(62, 207, 142, .12);
      --warn: #f5b454;
      --warn-soft: rgba(245, 180, 84, .12);
      --err: #f27272;
      --err-soft: rgba(242, 114, 114, .12);
      --purple: #a78bfa;
      --purple-soft: rgba(167, 139, 250, .12);
      --shadow: 0 1px 0 rgba(255, 255, 255, .03) inset, 0 8px 30px rgba(0, 0, 0, .28);
      --shadow-lg: 0 20px 50px rgba(0, 0, 0, .55);
      --backdrop: rgba(6, 8, 12, .72);
    }

    [data-theme="light"] {
      --bg: #f5f6f8;
      --surface: #ffffff;
      --surface-2: #f7f8fa;
      --surface-3: #eef0f4;
      --line: rgba(15, 23, 42, .08);
      --line-2: rgba(15, 23, 42, .14);
      --text: #141821;
      --text-2: #525b6b;
      --text-3: #868f9f;
      --accent: #4f5ff0;
      --accent-soft: rgba(79, 95, 240, .09);
      --sky: #0284c7;
      --sky-soft: rgba(2, 132, 199, .10);
      --ok: #12a26b;
      --ok-soft: rgba(18, 162, 107, .10);
      --warn: #c98213;
      --warn-soft: rgba(201, 130, 19, .10);
      --err: #d64545;
      --err-soft: rgba(214, 69, 69, .10);
      --purple: #7c3aed;
      --purple-soft: rgba(124, 58, 237, .10);
      --shadow: 0 1px 2px rgba(15, 23, 42, .04), 0 4px 16px rgba(15, 23, 42, .04);
      --shadow-lg: 0 20px 48px rgba(15, 23, 42, .18);
      --backdrop: rgba(15, 23, 42, .35);
    }

    * { box-sizing: border-box; margin: 0; padding: 0; }

    body {
      font-family: var(--font);
      background: var(--bg);
      color: var(--text);
      font-size: 14px;
      line-height: 1.5;
      -webkit-font-smoothing: antialiased;
      transition: background .2s ease, color .2s ease;
    }

    .mono { font-family: var(--mono); }

    /* ==================== LAYOUT PRINCIPAL ==================== */
    .app {
      display: grid;
      grid-template-columns: 252px minmax(0, 1fr);
      min-height: 100vh;
    }

    aside.sidebar {
      border-right: 1px solid var(--line);
      background: var(--bg);
      padding: 22px 16px;
      display: flex;
      flex-direction: column;
      gap: 26px;
      position: sticky;
      top: 0;
      height: 100vh;
      overflow-y: auto;
    }

    main.workspace {
      padding: 28px 36px 56px;
      display: flex;
      flex-direction: column;
      gap: 24px;
      max-width: 1520px;
      width: 100%;
    }

    .view-panel {
      display: none;
      flex-direction: column;
      gap: 24px;
    }
    .view-panel.active { display: flex; }

    /* ==================== SIDEBAR ==================== */
    .brand {
      display: flex;
      gap: 11px;
      align-items: center;
      padding: 0 8px;
    }
    .brand-logo {
      width: 34px;
      height: 34px;
      border-radius: 9px;
      display: grid;
      place-items: center;
      background: linear-gradient(135deg, var(--accent), #b38cff);
      color: #fff;
      font-weight: 800;
      font-size: 13px;
      letter-spacing: -.02em;
      flex-shrink: 0;
      box-shadow: 0 4px 12px rgba(124, 140, 255, .25);
    }
    .brand b { display: block; font-size: 14px; letter-spacing: -.01em; line-height: 1.25; }
    .brand span { font-size: 12px; color: var(--text-3); }

    .nav-label {
      font-size: 11px;
      font-weight: 600;
      color: var(--text-3);
      text-transform: uppercase;
      letter-spacing: .08em;
      padding: 0 10px 8px;
    }

    .nav {
      display: flex;
      flex-direction: column;
      gap: 2px;
    }
    .nav button.nav-item {
      width: 100%;
      border: 0;
      background: transparent;
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 9px 10px;
      border-radius: var(--r-sm);
      color: var(--text-2);
      font: 500 13.5px var(--font);
      text-align: left;
      cursor: pointer;
      transition: background .15s, color .15s;
    }
    .nav button.nav-item:hover {
      background: var(--surface-2);
      color: var(--text);
    }
    .nav button.nav-item.active {
      background: var(--accent-soft);
      color: var(--text);
    }
    .nav button.nav-item.active svg { color: var(--accent); }
    .nav button.nav-item svg {
      width: 17px;
      height: 17px;
      flex-shrink: 0;
    }
    .nav-count {
      margin-left: auto;
      font-size: 11px;
      color: var(--text-3);
      font-family: var(--mono);
      display: inline-flex;
      align-items: center;
      gap: 5px;
    }
    .dot-sm {
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: var(--text-3);
      display: inline-block;
    }
    .dot-sm.ok { background: var(--ok); box-shadow: 0 0 6px var(--ok); }

    .side-foot {
      margin-top: auto;
      display: flex;
      flex-direction: column;
      gap: 10px;
      padding-top: 12px;
    }
    .endpoints-list {
      display: flex;
      flex-direction: column;
      gap: 6px;
    }
    .endpoint {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      padding: 7px 10px;
      border-radius: var(--r-sm);
      border: 1px solid var(--line);
      background: var(--surface);
      font-family: var(--mono);
      font-size: 11.5px;
      color: var(--text-2);
      cursor: pointer;
      transition: border-color .15s, color .15s, background .15s;
    }
    .endpoint:hover {
      border-color: var(--line-2);
      color: var(--text);
      background: var(--surface-2);
    }
    .endpoint span {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .endpoint svg { width: 13px; height: 13px; opacity: .55; flex-shrink: 0; }
    .endpoint:hover svg { opacity: 1; color: var(--accent); }

    .theme-toggle {
      display: flex;
      background: var(--surface-2);
      border: 1px solid var(--line);
      border-radius: var(--r-sm);
      padding: 3px;
      margin-top: 4px;
    }
    .theme-toggle button {
      flex: 1;
      border: 0;
      background: transparent;
      color: var(--text-3);
      padding: 6px;
      border-radius: 6px;
      font: 500 12px var(--font);
      cursor: pointer;
      display: flex;
      gap: 6px;
      justify-content: center;
      align-items: center;
      transition: background .15s, color .15s;
    }
    .theme-toggle button:hover { color: var(--text-2); }
    .theme-toggle button.on {
      background: var(--surface);
      color: var(--text);
      box-shadow: var(--shadow);
    }
    .theme-toggle svg { width: 14px; height: 14px; }

    /* ==================== CABEÇALHO DE PÁGINA ==================== */
    .page-head {
      display: flex;
      justify-content: space-between;
      align-items: flex-end;
      gap: 20px;
      flex-wrap: wrap;
    }
    .crumb {
      font-size: 12px;
      color: var(--text-3);
      margin-bottom: 5px;
      display: flex;
      gap: 7px;
      align-items: center;
    }
    .title-line {
      display: flex;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }
    h1 {
      font-size: 24px;
      font-weight: 650;
      letter-spacing: -.025em;
      line-height: 1.2;
    }

    .status-pill {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      font-size: 12px;
      font-weight: 500;
      padding: 4px 11px 4px 9px;
      border-radius: 99px;
      white-space: nowrap;
    }
    .status-pill.ok { color: var(--ok); background: var(--ok-soft); }
    .status-pill.warn { color: var(--warn); background: var(--warn-soft); }
    .status-pill.err { color: var(--err); background: var(--err-soft); }
    .status-pill.muted { color: var(--text-2); background: var(--surface-2); border: 1px solid var(--line); }

    .pulse {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: currentColor;
      position: relative;
      flex-shrink: 0;
    }
    .status-pill.ok .pulse::after {
      content: "";
      position: absolute;
      inset: -3px;
      border-radius: 50%;
      border: 2px solid currentColor;
      opacity: 0;
      animation: pulse 2.2s infinite;
    }
    @keyframes pulse {
      0% { transform: scale(.6); opacity: .75; }
      100% { transform: scale(1.9); opacity: 0; }
    }

    .actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }

    /* ==================== BOTÕES ==================== */
    .btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 7px;
      height: 34px;
      padding: 0 14px;
      border-radius: var(--r-sm);
      font: 500 13px var(--font);
      border: 1px solid var(--line-2);
      background: var(--surface);
      color: var(--text);
      cursor: pointer;
      white-space: nowrap;
      transition: background .15s, border-color .15s, color .15s, filter .15s, transform .05s;
    }
    .btn:hover:not(:disabled) { border-color: var(--text-3); background: var(--surface-2); }
    .btn:active:not(:disabled) { transform: translateY(1px); }
    .btn:disabled { opacity: .45; cursor: not-allowed; }
    .btn svg { width: 15px; height: 15px; flex-shrink: 0; }

    .btn-primary {
      background: var(--accent);
      border-color: var(--accent);
      color: #fff;
    }
    .btn-primary:hover:not(:disabled) {
      background: var(--accent);
      border-color: var(--accent);
      filter: brightness(1.08);
    }
    .btn-danger {
      background: var(--err-soft);
      border-color: rgba(242, 114, 114, .32);
      color: var(--err);
    }
    .btn-danger:hover:not(:disabled) {
      background: rgba(242, 114, 114, .2);
      border-color: var(--err);
    }
    .btn-warn {
      background: var(--warn-soft);
      border-color: rgba(245, 180, 84, .35);
      color: var(--warn);
    }
    .btn-warn:hover:not(:disabled) {
      background: rgba(245, 180, 84, .2);
      border-color: var(--warn);
    }
    .btn-sm { height: 29px; padding: 0 10px; font-size: 12px; }
    .btn-sm svg { width: 13px; height: 13px; }
    .btn-ghost { border-color: transparent; background: transparent; color: var(--text-3); }
    .btn-ghost:hover:not(:disabled) {
      color: var(--err);
      background: var(--err-soft);
      border-color: transparent;
    }
    .btn-subtle { border-color: transparent; background: transparent; color: var(--text-2); }
    .btn-subtle:hover:not(:disabled) {
      color: var(--text);
      background: var(--surface-2);
      border-color: transparent;
    }

    /* ==================== FAIXA DE KPIS ==================== */
    .kpis {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--r);
      box-shadow: var(--shadow);
      overflow: hidden;
    }
    .kpi {
      padding: 17px 22px 15px;
      border-left: 1px solid var(--line);
      min-width: 0;
    }
    .kpi:first-child { border-left: 0; }
    .kpi-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      color: var(--text-2);
      font-size: 12.5px;
      font-weight: 500;
    }
    .kpi-code {
      font-family: var(--mono);
      font-size: 11px;
      color: var(--text-3);
      flex-shrink: 0;
    }
    .kpi-val {
      font-size: 27px;
      font-weight: 650;
      letter-spacing: -.03em;
      margin-top: 5px;
      font-variant-numeric: tabular-nums;
      line-height: 1.15;
    }
    .spark {
      display: block;
      height: 26px;
      margin-top: 8px;
      width: 100%;
    }

    /* ==================== GRIDS E CARDS ==================== */
    .grid-main {
      display: grid;
      grid-template-columns: minmax(0, 1fr) 380px;
      gap: 24px;
      align-items: start;
    }
    .stack { display: flex; flex-direction: column; gap: 24px; min-width: 0; }

    .card {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--r);
      box-shadow: var(--shadow);
      overflow: hidden;
      min-width: 0;
    }
    .card-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      padding: 16px 20px;
      flex-wrap: wrap;
    }
    .card-head h2 {
      font-size: 15px;
      font-weight: 600;
      letter-spacing: -.01em;
    }
    .card-head p {
      font-size: 12.5px;
      color: var(--text-3);
      margin-top: 1px;
    }
    .card-body { padding: 16px 20px; border-top: 1px solid var(--line); }

    .card-controls {
      display: flex;
      gap: 10px;
      align-items: center;
      flex-wrap: wrap;
    }

    /* ==================== SEGMENTED & BUSCA ==================== */
    .seg {
      display: inline-flex;
      background: var(--surface-2);
      border: 1px solid var(--line);
      border-radius: var(--r-sm);
      padding: 3px;
      gap: 2px;
      flex-wrap: wrap;
    }
    .seg button {
      border: 0;
      background: transparent;
      color: var(--text-2);
      font: 500 12px var(--font);
      padding: 5px 10px;
      border-radius: 6px;
      cursor: pointer;
      transition: background .12s, color .12s;
    }
    .seg button:hover { color: var(--text); }
    .seg button.on {
      background: var(--surface);
      color: var(--text);
      box-shadow: 0 1px 3px rgba(0, 0, 0, .18);
    }

    .search {
      display: flex;
      align-items: center;
      gap: 8px;
      height: 32px;
      padding: 0 10px;
      border: 1px solid var(--line);
      border-radius: var(--r-sm);
      background: var(--surface-2);
      color: var(--text-3);
      width: 192px;
      transition: border-color .15s, box-shadow .15s;
    }
    .search:focus-within {
      border-color: var(--accent);
      box-shadow: 0 0 0 3px var(--accent-soft);
      color: var(--text-2);
    }
    .search svg { width: 14px; height: 14px; flex-shrink: 0; }
    .search input {
      border: 0;
      background: transparent;
      outline: none;
      color: var(--text);
      font: 13px var(--font);
      width: 100%;
    }
    .search input::placeholder { color: var(--text-3); }

    /* ==================== TABELAS ==================== */
    .table-wrap { overflow-x: auto; }
    table { width: 100%; border-collapse: collapse; }
    th {
      text-align: left;
      font-size: 11.5px;
      font-weight: 500;
      color: var(--text-3);
      padding: 9px 18px;
      background: var(--surface-2);
      border-top: 1px solid var(--line);
      border-bottom: 1px solid var(--line);
      white-space: nowrap;
    }
    td {
      padding: 12px 18px;
      border-bottom: 1px solid var(--line);
      vertical-align: middle;
    }
    tbody tr { transition: background .12s; }
    tbody tr:hover { background: var(--surface-2); }
    tbody tr:last-child td { border-bottom: 0; }

    .tag-name { font-weight: 550; font-size: 13.5px; }
    .tag-desc { font-size: 12px; color: var(--text-3); margin-top: 1px; }
    .addr {
      font-family: var(--mono);
      font-size: 12.5px;
      color: var(--accent);
      white-space: nowrap;
    }

    .type {
      display: inline-block;
      font-family: var(--mono);
      font-size: 11px;
      font-weight: 500;
      padding: 2px 7px;
      border-radius: 5px;
      letter-spacing: .02em;
      white-space: nowrap;
    }
    .t-BOOL { color: #a78bfa; background: rgba(167, 139, 250, .13); }
    .t-INT { color: #38bdf8; background: rgba(56, 189, 248, .13); }
    .t-DINT { color: #22d3ee; background: rgba(34, 211, 238, .13); }
    .t-REAL { color: #fb923c; background: rgba(251, 146, 60, .13); }
    .t-STRING { color: #4ade80; background: rgba(74, 222, 128, .13); }
    .t-OTHER { color: var(--text-2); background: var(--surface-3); }

    [data-theme="light"] .t-BOOL { color: #7c3aed; }
    [data-theme="light"] .t-INT { color: #0284c7; }
    [data-theme="light"] .t-DINT { color: #0e7490; }
    [data-theme="light"] .t-REAL { color: #c2410c; }
    [data-theme="light"] .t-STRING { color: #15803d; }

    /* Input unificado de valor + botão */
    .val-input {
      display: inline-flex;
      align-items: center;
      border: 1px solid var(--line);
      border-radius: var(--r-sm);
      background: var(--surface-2);
      height: 32px;
      width: 205px;
      transition: border-color .15s, box-shadow .15s;
      overflow: hidden;
    }
    .val-input.compact { width: 188px; }
    .val-input:focus-within {
      border-color: var(--accent);
      box-shadow: 0 0 0 3px var(--accent-soft);
    }
    .val-input input {
      border: 0;
      background: transparent;
      outline: none;
      color: var(--text);
      font: 500 13px var(--mono);
      padding: 0 10px;
      width: 100%;
      min-width: 0;
      font-variant-numeric: tabular-nums;
    }
    .val-input input:disabled { opacity: .45; cursor: not-allowed; }
    .val-input .unit {
      font-size: 11px;
      color: var(--text-3);
      padding-right: 8px;
      white-space: nowrap;
      flex-shrink: 0;
    }
    .val-input button {
      border: 0;
      border-left: 1px solid var(--line);
      background: transparent;
      color: var(--text-2);
      height: 100%;
      padding: 0 10px;
      cursor: pointer;
      font: 500 12px var(--font);
      white-space: nowrap;
      flex-shrink: 0;
      transition: background .12s, color .12s;
    }
    .val-input button:hover:not(:disabled) { color: var(--accent); background: var(--accent-soft); }
    .val-input button:disabled { opacity: .4; cursor: not-allowed; }

    /* Switch BOOL */
    .switch-wrap {
      display: inline-flex;
      align-items: center;
      gap: 10px;
      cursor: pointer;
      user-select: none;
    }
    .switch-wrap.disabled { opacity: .45; cursor: not-allowed; }
    .switch-wrap input { position: absolute; opacity: 0; width: 0; height: 0; }
    .switch-track {
      width: 36px;
      height: 20px;
      border-radius: 99px;
      background: var(--line-2);
      position: relative;
      transition: background .2s;
      flex-shrink: 0;
    }
    .switch-track::after {
      content: "";
      position: absolute;
      top: 2px;
      left: 2px;
      width: 16px;
      height: 16px;
      border-radius: 50%;
      background: #fff;
      transition: transform .2s;
      box-shadow: 0 1px 3px rgba(0, 0, 0, .3);
    }
    .switch-wrap input:checked + .switch-track { background: var(--ok); }
    .switch-wrap input:checked + .switch-track::after { transform: translateX(16px); }
    .switch-lbl {
      font: 500 12px var(--mono);
      color: var(--text-3);
      min-width: 58px;
      white-space: nowrap;
    }
    .switch-wrap input:checked ~ .switch-lbl { color: var(--ok); }

    .live-val {
      font: 600 14px var(--mono);
      color: var(--text);
      font-variant-numeric: tabular-nums;
    }
    .bool-pill {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font: 500 11.5px var(--mono);
      padding: 3px 9px;
      border-radius: 6px;
      white-space: nowrap;
    }
    .bool-pill.on { color: var(--ok); background: var(--ok-soft); }
    .bool-pill.off { color: var(--text-3); background: var(--surface-2); border: 1px solid var(--line); }
    .bool-pill.err { color: var(--err); background: var(--err-soft); }

    .src { font-size: 12px; color: var(--text-2); white-space: nowrap; }
    .src small { display: block; color: var(--text-3); font-family: var(--mono); font-size: 11px; }

    /* ==================== RODAPÉ DE CARD / CAMPOS ==================== */
    .card-foot {
      border-top: 1px solid var(--line);
      padding: 13px 20px;
      display: flex;
      gap: 9px;
      flex-wrap: wrap;
      align-items: center;
      background: var(--surface-2);
    }
    .card-foot .lbl {
      font-size: 12px;
      font-weight: 500;
      color: var(--text-3);
      margin-right: 4px;
      white-space: nowrap;
    }
    .field {
      height: 32px;
      border: 1px solid var(--line);
      border-radius: var(--r-sm);
      background: var(--surface);
      color: var(--text);
      padding: 0 10px;
      font: 13px var(--font);
      outline: none;
      transition: border-color .15s, box-shadow .15s;
    }
    .field:focus {
      border-color: var(--accent);
      box-shadow: 0 0 0 3px var(--accent-soft);
    }
    .field.mono { font-family: var(--mono); font-size: 12.5px; }
    .field::placeholder { color: var(--text-3); }

    .result-strip {
      display: none;
      border-top: 1px solid var(--line);
      padding: 9px 20px;
      background: var(--surface);
      font: 12.5px var(--mono);
      color: var(--accent);
    }
    .result-strip.show { display: block; }
    .result-strip.err { color: var(--err); }

    /* ==================== FORMULÁRIO DE CONEXÃO (CLIENTE) ==================== */
    .conn-grid {
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      align-items: flex-end;
    }
    .fg { display: flex; flex-direction: column; gap: 5px; }
    .fg label {
      font-size: 11.5px;
      font-weight: 500;
      color: var(--text-2);
    }
    .fg .field { height: 34px; width: 100%; }

    .banner {
      border-top: 1px solid var(--line);
      padding: 11px 20px;
      font-size: 13px;
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      align-items: center;
      justify-content: space-between;
    }
    .banner.info { background: var(--surface-2); color: var(--text-2); }
    .banner.ok { background: var(--ok-soft); color: var(--ok); }
    .banner.err { background: var(--err-soft); color: var(--err); }
    .banner strong { font-weight: 600; }

    /* ==================== CLIENTES CONECTADOS ==================== */
    .client-item {
      display: flex;
      gap: 12px;
      padding: 13px 20px;
      border-top: 1px solid var(--line);
      align-items: center;
    }
    .avatar {
      width: 34px;
      height: 34px;
      border-radius: 9px;
      background: var(--ok-soft);
      color: var(--ok);
      display: grid;
      place-items: center;
      flex-shrink: 0;
    }
    .avatar svg { width: 17px; height: 17px; }
    .client-main { flex: 1; min-width: 0; }
    .client-main b {
      font-weight: 550;
      font-size: 13px;
      font-family: var(--mono);
      display: block;
    }
    .client-main div {
      font-size: 11.5px;
      color: var(--text-3);
      font-family: var(--mono);
      margin-top: 1px;
    }
    .client-meta { text-align: right; font-size: 11.5px; color: var(--text-3); flex-shrink: 0; }
    .client-meta b {
      display: block;
      color: var(--text);
      font-family: var(--mono);
      font-weight: 550;
      font-size: 13px;
      font-variant-numeric: tabular-nums;
    }

    .empty-state {
      padding: 24px 20px;
      text-align: center;
      color: var(--text-3);
      font-size: 13px;
      border-top: 1px solid var(--line);
    }

    /* ==================== LOG DE ATIVIDADE ==================== */
    .log-list {
      max-height: 410px;
      overflow-y: auto;
      border-top: 1px solid var(--line);
      font-family: var(--mono);
      font-size: 12px;
    }
    .log-list.full { max-height: calc(100vh - 280px); min-height: 320px; }
    .log-row {
      display: grid;
      grid-template-columns: 74px 90px minmax(0, 1fr);
      gap: 10px;
      padding: 8px 20px;
      border-bottom: 1px solid var(--line);
      align-items: baseline;
    }
    .log-row.full-row {
      grid-template-columns: 98px 84px 96px 145px minmax(0, 1fr);
    }
    .log-row:hover { background: var(--surface-2); }
    .log-row:last-child { border-bottom: 0; }
    .log-t { color: var(--text-3); }
    .log-a { font-size: 10.5px; font-weight: 600; letter-spacing: .03em; }
    .log-d { color: var(--text-2); word-break: break-word; }
    .log-d em { font-style: normal; color: var(--text-3); }
    .log-origin {
      font-size: 10.5px;
      font-weight: 600;
      padding: 1px 6px;
      border-radius: 4px;
      width: fit-content;
    }
    .orig-srv { background: var(--accent-soft); color: var(--accent); }
    .orig-cli { background: var(--ok-soft); color: var(--ok); }

    .a-READ { color: var(--sky); }
    .a-WRITE, .a-MASK_WRITE { color: var(--ok); }
    .a-FORCE, .a-CONFIG { color: var(--warn); }
    .a-SESSION, .a-CONNECT, .a-START, .a-ADD_TAG, .a-DEL_TAG { color: var(--purple); }
    .a-DISCONNECT, .a-ERROR { color: var(--err); }

    /* ==================== REFERÊNCIA PCCC ==================== */
    .ref-compact {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      border-top: 1px solid var(--line);
    }
    .ref-cell {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      padding: 9px 16px;
      border-bottom: 1px solid var(--line);
      cursor: pointer;
      transition: background .12s;
    }
    .ref-cell:nth-child(odd) { border-right: 1px solid var(--line); }
    .ref-cell:hover { background: var(--surface-2); }
    .ref-cell code { font: 500 12px var(--mono); color: var(--accent); }
    .ref-cell span { font-size: 11.5px; color: var(--text-3); text-align: right; }

    .ref-cards {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(310px, 1fr));
      gap: 16px;
    }
    .ref-card-item {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--r);
      padding: 16px 18px;
      box-shadow: var(--shadow);
      display: flex;
      flex-direction: column;
      gap: 10px;
    }
    .ref-card-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
    }
    .ref-card-top code { font: 600 15px var(--mono); color: var(--accent); }
    .ref-card-item p { font-size: 13px; color: var(--text-2); }
    .ref-card-actions { display: flex; gap: 8px; margin-top: auto; padding-top: 4px; }

    /* ==================== MODAL NOVA TAG ==================== */
    .modal-backdrop {
      position: fixed;
      inset: 0;
      background: var(--backdrop);
      display: none;
      place-items: center;
      padding: 20px;
      z-index: 90;
      backdrop-filter: blur(4px);
    }
    .modal-backdrop.open { display: grid; }
    .modal {
      width: 100%;
      max-width: 440px;
      background: var(--surface);
      border: 1px solid var(--line-2);
      border-radius: 12px;
      box-shadow: var(--shadow-lg);
      overflow: hidden;
    }
    .modal-head {
      padding: 16px 20px;
      border-bottom: 1px solid var(--line);
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    .modal-head h3 { font-size: 15px; font-weight: 600; }
    .modal-body {
      padding: 18px 20px;
      display: flex;
      flex-direction: column;
      gap: 14px;
    }
    .modal-foot {
      padding: 13px 20px;
      border-top: 1px solid var(--line);
      background: var(--surface-2);
      display: flex;
      justify-content: flex-end;
      gap: 8px;
    }

    /* ==================== TOAST ==================== */
    .toast {
      position: fixed;
      bottom: 22px;
      right: 22px;
      background: var(--surface);
      color: var(--text);
      border: 1px solid var(--line-2);
      border-left: 3px solid var(--accent);
      padding: 11px 16px;
      border-radius: var(--r-sm);
      font-size: 13px;
      box-shadow: var(--shadow-lg);
      opacity: 0;
      transform: translateY(8px);
      pointer-events: none;
      transition: opacity .18s, transform .18s;
      z-index: 100;
      max-width: 380px;
    }
    .toast.show { opacity: 1; transform: translateY(0); }
    .toast.ok { border-left-color: var(--ok); }
    .toast.err { border-left-color: var(--err); }

    /* ==================== SCROLLBAR & RESPONSIVO ==================== */
    ::-webkit-scrollbar { width: 10px; height: 10px; }
    ::-webkit-scrollbar-thumb {
      background: var(--line-2);
      border-radius: 10px;
      border: 3px solid var(--surface);
    }
    ::-webkit-scrollbar-track { background: transparent; }

    @media (max-width: 1180px) {
      .grid-main { grid-template-columns: 1fr; }
    }
    @media (max-width: 900px) {
      .app { grid-template-columns: 1fr; }
      aside.sidebar {
        position: static;
        height: auto;
        border-right: 0;
        border-bottom: 1px solid var(--line);
        padding: 16px;
        gap: 14px;
      }
      .nav { flex-direction: row; flex-wrap: wrap; gap: 6px; }
      .nav button.nav-item { width: auto; }
      .side-foot { flex-direction: row; flex-wrap: wrap; align-items: center; justify-content: space-between; margin-top: 0; }
      .endpoints-list { flex-direction: row; flex-wrap: wrap; }
      main.workspace { padding: 20px 16px 40px; }
      .kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .kpi:nth-child(3) { border-left: 0; border-top: 1px solid var(--line); }
      .kpi:nth-child(4) { border-top: 1px solid var(--line); }
    }
    @media (max-width: 520px) {
      .kpis { grid-template-columns: 1fr; }
      .kpi { border-left: 0; border-top: 1px solid var(--line); }
      .kpi:first-child { border-top: 0; }
      .log-row.full-row { grid-template-columns: 70px 80px minmax(0, 1fr); }
      .log-row.full-row .hide-sm { display: none; }
    }
  </style>
</head>
<body>
  <div class="app">
    <!-- ==================== SIDEBAR ==================== -->
    <aside class="sidebar">
      <div class="brand">
        <div class="brand-logo">PC</div>
        <div>
          <b>PCCC Studio</b>
          <span>EtherNet/IP · Rockwell</span>
        </div>
      </div>

      <div>
        <div class="nav-label">Modos</div>
        <nav class="nav" role="tablist">
          <button class="nav-item active" id="nav-server" onclick="switchView('server')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/></svg>
            <span>Simulador</span>
            <span class="nav-count" id="navServerCount">0</span>
          </button>
          <button class="nav-item" id="nav-client" onclick="switchView('client')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg>
            <span>Cliente (CLP Real)</span>
            <span class="nav-count" id="navClientState"><span class="dot-sm" id="navClientDot"></span></span>
          </button>
        </nav>
      </div>

      <div>
        <div class="nav-label">Ferramentas</div>
        <nav class="nav">
          <button class="nav-item" id="nav-logs" onclick="switchView('logs')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4 6h16M4 12h16M4 18h10"/></svg>
            <span>Log completo</span>
            <span class="nav-count" id="navLogCount">0</span>
          </button>
          <button class="nav-item" id="nav-ref" onclick="switchView('ref')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 8v4M12 16h.01"/></svg>
            <span>Referência de endereços</span>
          </button>
        </nav>
      </div>

      <div class="side-foot">
        <div>
          <div class="nav-label" style="padding-left:0; padding-bottom:6px;">Endpoints EtherNet/IP</div>
          <div class="endpoints-list" id="ipChips"></div>
        </div>

        <div class="theme-toggle" role="group" aria-label="Tema da interface">
          <button id="themeDarkBtn" class="on" onclick="setTheme('dark')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>
            Escuro
          </button>
          <button id="themeLightBtn" onclick="setTheme('light')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>
            Claro
          </button>
        </div>
      </div>
    </aside>

    <!-- ==================== CONTEÚDO PRINCIPAL ==================== -->
    <main class="workspace">

      <!-- ==================== VIEW 1: SIMULADOR (SERVIDOR PCCC) ==================== -->
      <section class="view-panel active" id="view-server">
        <div class="page-head">
          <div>
            <div class="crumb">Simulador <span>/</span> Servidor PCCC · CIP 0x4B</div>
            <div class="title-line">
              <h1 id="plcName">MicroLogix Simulator</h1>
              <span class="status-pill ok" id="srvStatusPill">
                <span class="pulse"></span>
                <span id="srvPortText">Ouvindo em TCP 44818</span>
              </span>
            </div>
          </div>
          <div class="actions">
            <button class="btn" id="pauseBtn" onclick="togglePause()">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>
              <span id="pauseBtnLabel">Pausar</span>
            </button>
            <button class="btn btn-primary" onclick="saveConfig()">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><path d="M17 21v-8H7v8M7 3v5h8"/></svg>
              Salvar tags
            </button>
          </div>
        </div>

        <!-- Faixa de KPIs do Servidor -->
        <section class="kpis">
          <div class="kpi">
            <div class="kpi-top"><span>Clientes conectados</span><span class="kpi-code">EIP</span></div>
            <div class="kpi-val" id="kpiClients">0</div>
            <svg class="spark" id="sparkClients" viewBox="0 0 100 26" preserveAspectRatio="none"></svg>
          </div>
          <div class="kpi">
            <div class="kpi-top"><span>Leituras</span><span class="kpi-code">0xA2</span></div>
            <div class="kpi-val" id="kpiReads">0</div>
            <svg class="spark" id="sparkReads" viewBox="0 0 100 26" preserveAspectRatio="none"></svg>
          </div>
          <div class="kpi">
            <div class="kpi-top"><span>Escritas</span><span class="kpi-code">0xAA</span></div>
            <div class="kpi-val" id="kpiWrites">0</div>
            <svg class="spark" id="sparkWrites" viewBox="0 0 100 26" preserveAspectRatio="none"></svg>
          </div>
          <div class="kpi">
            <div class="kpi-top"><span>Escritas bit/máscara</span><span class="kpi-code">0xAB</span></div>
            <div class="kpi-val" id="kpiMaskWrites">0</div>
            <svg class="spark" id="sparkMask" viewBox="0 0 100 26" preserveAspectRatio="none"></svg>
          </div>
        </section>

        <div class="grid-main">
          <!-- Tabela de Memória Local -->
          <section class="card">
            <div class="card-head">
              <div>
                <h2>Memória local</h2>
                <p>Monitore e force valores da tabela</p>
              </div>
              <div class="card-controls">
                <div class="search">
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
                  <input type="text" id="tagSearch" placeholder="Buscar tag ou endereço" oninput="onTagSearch(this.value)" />
                </div>
                <div class="seg" id="filterBar">
                  <button class="on" onclick="setFilter('ALL', this)">Todos</button>
                  <button onclick="setFilter('BOOL', this)">BOOL</button>
                  <button onclick="setFilter('INT', this)">INT</button>
                  <button onclick="setFilter('REAL', this)">REAL</button>
                  <button onclick="setFilter('DINT', this)">DINT</button>
                  <button onclick="setFilter('STRING', this)">STRING</button>
                </div>
              </div>
            </div>

            <div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Tag</th>
                    <th>Endereço</th>
                    <th>Tipo</th>
                    <th>Valor</th>
                    <th>Última origem</th>
                    <th style="width:44px;"></th>
                  </tr>
                </thead>
                <tbody id="tagsBody"></tbody>
              </table>
            </div>

            <div class="result-strip" id="quickResult"></div>

            <div class="card-foot">
              <span class="lbl">Acesso rápido</span>
              <input class="field mono" type="text" id="quickAddr" placeholder="N7:5, B3:1/0, C5:0.ACC" style="width:195px;"
                     onkeydown="if(event.key==='Enter') quickRead()" />
              <input class="field mono" type="text" id="quickVal" placeholder="Valor" style="width:125px;"
                     onkeydown="if(event.key==='Enter') quickWrite()" />
              <button class="btn btn-sm" onclick="quickRead()">Ler</button>
              <button class="btn btn-sm btn-primary" onclick="quickWrite()">Forçar</button>
              <span style="flex:1; min-width:8px;"></span>
              <button class="btn btn-sm" onclick="openNewTagModal()">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>
                Nova tag
              </button>
            </div>
          </section>

          <!-- Coluna Direita: Clientes + Log -->
          <div class="stack">
            <section class="card">
              <div class="card-head">
                <div>
                  <h2>Clientes conectados</h2>
                  <p>Sessões EtherNet/IP ativas</p>
                </div>
                <span class="kpi-code" id="srvPortBadge">TCP 44818</span>
              </div>
              <div id="clientsBox"></div>
            </section>

            <section class="card">
              <div class="card-head">
                <div>
                  <h2>Atividade</h2>
                  <p id="logCount">0 eventos registrados</p>
                </div>
                <div class="actions">
                  <button class="btn btn-sm btn-subtle" onclick="switchView('logs')">Ver tudo</button>
                  <button class="btn btn-sm" onclick="clearLogView('server')">Limpar</button>
                </div>
              </div>
              <div class="log-list" id="logBox"></div>
            </section>
          </div>
        </div>
      </section>

      <!-- ==================== VIEW 2: CLIENTE (CLP REAL) ==================== -->
      <section class="view-panel" id="view-client">
        <div class="page-head">
          <div>
            <div class="crumb">Cliente <span>/</span> Conexão ativa com CLP Rockwell</div>
            <div class="title-line">
              <h1>Cliente (CLP Real)</h1>
              <span class="status-pill muted" id="cliStatusPill">
                <span class="pulse"></span>
                <span id="cliStatusText">Desconectado</span>
              </span>
            </div>
          </div>
          <div class="actions">
            <button class="btn" onclick="fillLocalSimulator()" title="Preenche 127.0.0.1 e a porta local do simulador">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="5 3 19 12 5 21 5 3"/></svg>
              Testar no Simulador Local
            </button>
            <button class="btn" id="btnCliPolling" onclick="toggleClientPolling()" disabled>Pausar polling</button>
          </div>
        </div>

        <!-- Barra de Conexão -->
        <section class="card">
          <div class="card-head">
            <div>
              <h2>Conexão EtherNet/IP PCCC</h2>
              <p>Compatível com MicroLogix 1100/1400 e SLC 5/05 via CIP Execute PCCC (0x4B)</p>
            </div>
          </div>
          <div class="card-body">
            <div class="conn-grid">
              <div class="fg" style="flex:1.5; min-width:190px;">
                <label for="cliHost">IP / Host do CLP</label>
                <input class="field mono" type="text" id="cliHost" placeholder="Ex.: 192.168.0.10"
                       onkeydown="if(event.key==='Enter') clientConnect()" />
              </div>
              <div class="fg" style="width:110px;">
                <label for="cliPort">Porta TCP</label>
                <input class="field mono" type="number" id="cliPort" value="44818" min="1" max="65535" />
              </div>
              <div class="fg" style="width:125px;">
                <label for="cliInterval">Polling (ms)</label>
                <input class="field mono" type="number" id="cliInterval" value="500" min="100" max="60000" step="100" />
              </div>
              <div class="fg" style="width:125px;">
                <label for="cliSlot">Slot (opcional)</label>
                <input class="field mono" type="number" id="cliSlot" placeholder="Direto" min="0" max="31"
                       title="Deixe vazio para MicroLogix / SLC 500 direto. Informe o slot para roteamento via backplane." />
              </div>
              <div class="actions">
                <button class="btn btn-primary" id="btnCliConnect" onclick="clientConnect()">Conectar</button>
                <button class="btn btn-danger" id="btnCliDisconnect" onclick="clientDisconnect()" disabled>Desconectar</button>
              </div>
            </div>
          </div>
          <div class="banner info" id="cliBanner">
            Informe o IP de um CLP Rockwell (ex.: MicroLogix 1100/1400 ou SLC 5/05) na porta 44818 e clique em Conectar.
          </div>
        </section>

        <!-- KPIs do Cliente -->
        <section class="kpis">
          <div class="kpi">
            <div class="kpi-top"><span>Latência (RTT)</span><span class="kpi-code">ms</span></div>
            <div class="kpi-val" id="cliKpiRtt">--</div>
            <svg class="spark" id="sparkCliRtt" viewBox="0 0 100 26" preserveAspectRatio="none"></svg>
          </div>
          <div class="kpi">
            <div class="kpi-top"><span>Leituras enviadas</span><span class="kpi-code">0xA2</span></div>
            <div class="kpi-val" id="cliKpiReads">0</div>
            <svg class="spark" id="sparkCliReads" viewBox="0 0 100 26" preserveAspectRatio="none"></svg>
          </div>
          <div class="kpi">
            <div class="kpi-top"><span>Escritas enviadas</span><span class="kpi-code">0xAA/AB</span></div>
            <div class="kpi-val" id="cliKpiWrites">0</div>
            <svg class="spark" id="sparkCliWrites" viewBox="0 0 100 26" preserveAspectRatio="none"></svg>
          </div>
          <div class="kpi">
            <div class="kpi-top"><span>Erros</span><span class="kpi-code">STS/TCP</span></div>
            <div class="kpi-val" id="cliKpiErrors">0</div>
            <svg class="spark" id="sparkCliErrors" viewBox="0 0 100 26" preserveAspectRatio="none"></svg>
          </div>
        </section>

        <div class="grid-main">
          <!-- Watchlist + Acesso Pontual -->
          <section class="card">
            <div class="card-head">
              <div>
                <h2>Monitoramento contínuo (Watchlist)</h2>
                <p id="cliPollBadge">Intervalo: 500 ms</p>
              </div>
              <div class="card-controls">
                <div class="search">
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
                  <input type="text" id="cliSearch" placeholder="Filtrar watchlist" oninput="onClientSearch(this.value)" />
                </div>
              </div>
            </div>

            <div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Tag / Descrição</th>
                    <th>Endereço</th>
                    <th>Tipo</th>
                    <th>Valor lido</th>
                    <th>Escrever no CLP</th>
                    <th>Atualizado</th>
                    <th style="width:44px;"></th>
                  </tr>
                </thead>
                <tbody id="cliWatchBody"></tbody>
              </table>
            </div>

            <!-- Adicionar à Watchlist -->
            <div class="card-foot">
              <span class="lbl">Monitorar</span>
              <input class="field mono" type="text" id="cliNewAddr" placeholder="Ex.: C5:0.ACC" style="width:165px;"
                     onkeydown="if(event.key==='Enter') clientAddWatch()" />
              <input class="field" type="text" id="cliNewName" placeholder="Nome opcional" style="width:145px;"
                     onkeydown="if(event.key==='Enter') clientAddWatch()" />
              <input class="field" type="text" id="cliNewDesc" placeholder="Descrição opcional" style="flex:1; min-width:130px;"
                     onkeydown="if(event.key==='Enter') clientAddWatch()" />
              <button class="btn btn-sm btn-primary" onclick="clientAddWatch()">+ Monitorar</button>
            </div>

            <div class="result-strip" id="cliQuickResult"></div>

            <!-- Leitura / Escrita Pontual -->
            <div class="card-foot" style="background: var(--surface);">
              <span class="lbl">Acesso pontual</span>
              <input class="field mono" type="text" id="cliQuickAddr" placeholder="Ex.: C5:0.ACC, N7:0" style="width:190px;"
                     onkeydown="if(event.key==='Enter') clientQuickRead()" />
              <input class="field mono" type="text" id="cliQuickVal" placeholder="Valor" style="width:135px;"
                     onkeydown="if(event.key==='Enter') clientQuickWrite()" />
              <button class="btn btn-sm" onclick="clientQuickRead()">Ler agora</button>
              <button class="btn btn-sm btn-primary" onclick="clientQuickWrite()">Escrever agora</button>
            </div>
          </section>

          <!-- Coluna Direita do Cliente -->
          <div class="stack">
            <section class="card">
              <div class="card-head">
                <div>
                  <h2>Atividade do cliente</h2>
                  <p id="cliLogCount">0 eventos registrados</p>
                </div>
                <div class="actions">
                  <button class="btn btn-sm btn-subtle" onclick="switchView('logs')">Ver tudo</button>
                  <button class="btn btn-sm" onclick="clearLogView('client')">Limpar</button>
                </div>
              </div>
              <div class="log-list" id="cliLogBox"></div>
            </section>

            <section class="card">
              <div class="card-head">
                <div>
                  <h2>Referência rápida PCCC</h2>
                  <p>Clique para preencher no campo de monitoramento</p>
                </div>
              </div>
              <div class="ref-compact" id="cliRefQuick"></div>
            </section>
          </div>
        </div>
      </section>

      <!-- ==================== VIEW 3: LOG COMPLETO ==================== -->
      <section class="view-panel" id="view-logs">
        <div class="page-head">
          <div>
            <div class="crumb">Ferramentas <span>/</span> Diagnóstico</div>
            <div class="title-line">
              <h1>Log completo de comunicação</h1>
              <span class="status-pill muted" id="fullLogBadge">0 eventos</span>
            </div>
          </div>
          <div class="actions">
            <button class="btn" onclick="clearLogView('all')">Limpar visualização</button>
          </div>
        </div>

        <section class="card">
          <div class="card-head">
            <div class="card-controls">
              <div class="seg" id="logSourceSeg">
                <button class="on" onclick="setLogSource('ALL', this)">Todos</button>
                <button onclick="setLogSource('SERVER', this)">Servidor</button>
                <button onclick="setLogSource('CLIENT', this)">Cliente</button>
              </div>
              <div class="seg" id="logActionSeg">
                <button class="on" onclick="setLogAction('ALL', this)">Todas ações</button>
                <button onclick="setLogAction('READ', this)">READ</button>
                <button onclick="setLogAction('WRITE', this)">WRITE</button>
                <button onclick="setLogAction('FORCE', this)">FORCE</button>
                <button onclick="setLogAction('SESSION', this)">CONEXÃO</button>
                <button onclick="setLogAction('ERROR', this)">ERROS</button>
              </div>
            </div>
            <div class="search" style="width:240px;">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
              <input type="text" id="logSearch" placeholder="Filtrar IP, endereço ou texto" oninput="onLogSearch(this.value)" />
            </div>
          </div>
          <div class="log-list full" id="fullLogBox"></div>
        </section>
      </section>

      <!-- ==================== VIEW 4: REFERÊNCIA DE ENDEREÇOS ==================== -->
      <section class="view-panel" id="view-ref">
        <div class="page-head">
          <div>
            <div class="crumb">Ferramentas <span>/</span> Documentação rápida</div>
            <div class="title-line">
              <h1>Referência de endereços PCCC</h1>
              <span class="status-pill muted">MicroLogix 1100/1400 · SLC 500</span>
            </div>
          </div>
        </div>

        <div class="ref-cards" id="refCardsGrid"></div>
      </section>

    </main>
  </div>

  <!-- ==================== MODAL: ADICIONAR NOVA TAG ==================== -->
  <div class="modal-backdrop" id="newTagModal" onclick="if(event.target===this) closeNewTagModal()">
    <div class="modal" role="dialog" aria-modal="true" aria-labelledby="newTagTitle">
      <div class="modal-head">
        <h3 id="newTagTitle">Adicionar tag à memória local</h3>
        <button class="btn btn-sm btn-subtle" onclick="closeNewTagModal()" aria-label="Fechar">✕</button>
      </div>
      <div class="modal-body">
        <div class="fg">
          <label for="newTagName">Nome da tag</label>
          <input class="field" type="text" id="newTagName" placeholder="Ex.: Bomba_01" />
        </div>
        <div class="fg">
          <label for="newTagAddr">Endereço PCCC</label>
          <input class="field mono" type="text" id="newTagAddr" placeholder="Ex.: B3:0/4, N7:5, F8:3, ST10:2" />
        </div>
        <div class="fg">
          <label for="newTagDesc">Descrição (opcional)</label>
          <input class="field" type="text" id="newTagDesc" placeholder="Ex.: Acionamento da bomba principal" />
        </div>
        <div class="fg">
          <label for="newTagInit">Valor inicial (opcional)</label>
          <input class="field mono" type="text" id="newTagInit" placeholder="Ex.: true, 1200, 25.5"
                 onkeydown="if(event.key==='Enter') addTag()" />
        </div>
      </div>
      <div class="modal-foot">
        <button class="btn" onclick="closeNewTagModal()">Cancelar</button>
        <button class="btn btn-primary" onclick="addTag()">Adicionar tag</button>
      </div>
    </div>
  </div>

  <div class="toast" id="toast"></div>

  <script>
    // ==================== ESTADO DA INTERFACE ====================
    let currentView = 'server';
    let currentFilter = 'ALL';
    let tagSearchQuery = '';
    let cliSearchQuery = '';
    let logSourceFilter = 'ALL';
    let logActionFilter = 'ALL';
    let logSearchQuery = '';
    let paused = false;
    let lastState = null;

    // Marca de limpeza visual dos logs (não apaga no servidor)
    let clearedServerKey = null;
    let clearedClientKey = null;

    // Histórico para mini-gráficos (sparklines) em tempo real
    const SPARK_LEN = 18;
    const sparkHistory = {
      srvClients: new Array(SPARK_LEN).fill(0),
      srvReads: new Array(SPARK_LEN).fill(0),
      srvWrites: new Array(SPARK_LEN).fill(0),
      srvMask: new Array(SPARK_LEN).fill(0),
      cliRtt: new Array(SPARK_LEN).fill(0),
      cliReads: new Array(SPARK_LEN).fill(0),
      cliWrites: new Array(SPARK_LEN).fill(0),
      cliErrors: new Array(SPARK_LEN).fill(0),
    };
    let prevCounters = null;

    const PCCC_REF = [
      { addr: 'B3:0/0',   type: 'BOOL',   short: 'Bit (BOOL)',        desc: 'Bit individual em arquivo Binary (B3). Suporta leitura e escrita mascarada (0xAB).' },
      { addr: 'N7:0',     type: 'INT',    short: 'Inteiro 16-bit',    desc: 'Inteiro com sinal de 16 bits (-32768 a 32767) no arquivo Integer (N7).' },
      { addr: 'F8:0',     type: 'REAL',   short: 'Float 32-bit',      desc: 'Número de ponto flutuante IEEE-754 de 32 bits no arquivo Float (F8).' },
      { addr: 'L9:0',     type: 'DINT',   short: 'Long 32-bit',       desc: 'Inteiro longo com sinal de 32 bits no arquivo Long (L9), comum em MicroLogix.' },
      { addr: 'C5:0.ACC', type: 'INT',    short: 'Acum. Contador',    desc: 'Valor acumulado (ACC) do contador C5:0. Também suporta .PRE e bits /CU, /CD, /DN.' },
      { addr: 'C5:0/DN',  type: 'BOOL',   short: 'Bit Done Cont.',    desc: 'Bit Done (/DN) do contador C5:0 — ativo quando ACC atinge PRE.' },
      { addr: 'T4:0.ACC', type: 'INT',    short: 'Acum. Timer',       desc: 'Valor acumulado (ACC) do temporizador T4:0. Também suporta .PRE.' },
      { addr: 'T4:0/DN',  type: 'BOOL',   short: 'Bit Done Timer',    desc: 'Bit Done (/DN) do temporizador T4:0. Também suporta /EN e /TT.' },
      { addr: 'I:0/0',    type: 'BOOL',   short: 'Entrada Digital',   desc: 'Bit de imagem de entrada física (Input file I1).' },
      { addr: 'O:0/0',    type: 'BOOL',   short: 'Saída Digital',     desc: 'Bit de imagem de saída física (Output file O0).' },
      { addr: 'ST10:0',   type: 'STRING', short: 'String (82 ch)',    desc: 'Cadeia de texto no formato SLC/MicroLogix (2 bytes de tamanho + até 82 caracteres).' },
      { addr: 'T4:0.PRE', type: 'INT',    short: 'Preset Timer',      desc: 'Valor de preset (PRE) do temporizador T4:0.' },
    ];

    // ==================== TEMA ESCURO / CLARO ====================
    function setTheme(theme) {
      const t = theme === 'light' ? 'light' : 'dark';
      document.documentElement.dataset.theme = t;
      document.getElementById('themeDarkBtn').classList.toggle('on', t === 'dark');
      document.getElementById('themeLightBtn').classList.toggle('on', t === 'light');
      try { localStorage.setItem('pccc_ui_theme', t); } catch (_) {}
      renderAllSparklines();
    }

    (function initTheme() {
      const params = new URLSearchParams(window.location.search);
      const qTheme = params.get('theme');
      let saved = 'dark';
      try { saved = localStorage.getItem('pccc_ui_theme') || 'dark'; } catch (_) {}
      setTheme(qTheme === 'light' || qTheme === 'dark' ? qTheme : saved);
      const qView = params.get('view');
      if (qView && ['server', 'client', 'logs', 'ref'].includes(qView)) {
        switchView(qView);
      }
    })();

    // ==================== UTILITÁRIOS ====================
    function escapeHtml(value) {
      return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }

    function fmtNum(n) {
      return Number(n || 0).toLocaleString('pt-BR');
    }

    function inferUnit(name, desc) {
      const text = `${name || ''} ${desc || ''}`;
      if (/\bRPM\b/i.test(text)) return 'RPM';
      if (/celsius|°c|_c\b/i.test(text)) return '°C';
      if (/\bbar\b/i.test(text)) return 'bar';
      if (/porcentagem|%/i.test(text)) return '%';
      if (/segundos|\b_s\b/i.test(text)) return 's';
      if (/pe[cç]as/i.test(text)) return 'pç';
      return '';
    }

    function typeBadgeClass(type) {
      const known = ['BOOL', 'INT', 'DINT', 'REAL', 'STRING'];
      return known.includes(type) ? `t-${type}` : 't-OTHER';
    }

    function showToast(msg, kind = 'info') {
      const el = document.getElementById('toast');
      el.textContent = msg;
      el.className = `toast show ${kind === 'ok' ? 'ok' : kind === 'err' ? 'err' : ''}`;
      clearTimeout(window._toastTimer);
      window._toastTimer = setTimeout(() => { el.classList.remove('show'); }, 3000);
    }

    function copyText(text) {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text)
          .then(() => showToast(`Copiado: ${text}`, 'ok'))
          .catch(() => showToast(text));
      } else {
        showToast(text);
      }
    }

    // ==================== NAVEGAÇÃO ====================
    function switchView(view) {
      currentView = view;
      document.querySelectorAll('.nav-item').forEach(b => b.classList.remove('active'));
      document.querySelectorAll('.view-panel').forEach(p => p.classList.remove('active'));
      const navEl = document.getElementById(`nav-${view}`);
      const panelEl = document.getElementById(`view-${view}`);
      if (navEl) navEl.classList.add('active');
      if (panelEl) panelEl.classList.add('active');
      if (lastState && view === 'logs') renderFullLog();
    }

    function setFilter(f, btn) {
      currentFilter = f;
      document.querySelectorAll('#filterBar button').forEach(b => b.classList.remove('on'));
      btn.classList.add('on');
      if (lastState) renderTags(lastState.tags, true);
    }

    function onTagSearch(val) {
      tagSearchQuery = (val || '').trim().toLowerCase();
      if (lastState) renderTags(lastState.tags, true);
    }

    function onClientSearch(val) {
      cliSearchQuery = (val || '').trim().toLowerCase();
      if (lastState && lastState.client) renderClientWatchlist(lastState.client.watchlist, lastState.client.connected, true);
    }

    function setLogSource(src, btn) {
      logSourceFilter = src;
      document.querySelectorAll('#logSourceSeg button').forEach(b => b.classList.remove('on'));
      btn.classList.add('on');
      renderFullLog();
    }

    function setLogAction(act, btn) {
      logActionFilter = act;
      document.querySelectorAll('#logActionSeg button').forEach(b => b.classList.remove('on'));
      btn.classList.add('on');
      renderFullLog();
    }

    function onLogSearch(val) {
      logSearchQuery = (val || '').trim().toLowerCase();
      renderFullLog();
    }

    function eventKey(e) {
      return `${e.time}|${e.action}|${e.source}|${e.detail}`;
    }

    function sliceEventsAfterClear(events, clearKey) {
      if (!clearKey || !events || !events.length) return events || [];
      const idx = events.findIndex(e => eventKey(e) === clearKey);
      return idx === -1 ? events : events.slice(0, idx);
    }

    function clearLogView(scope) {
      if (!lastState) return;
      if ((scope === 'server' || scope === 'all') && lastState.events && lastState.events.length) {
        clearedServerKey = eventKey(lastState.events[0]);
      }
      if ((scope === 'client' || scope === 'all') && lastState.client && lastState.client.events && lastState.client.events.length) {
        clearedClientKey = eventKey(lastState.client.events[0]);
      }
      renderLogBox('logBox', 'logCount', sliceEventsAfterClear(lastState.events, clearedServerKey));
      if (lastState.client) {
        renderLogBox('cliLogBox', 'cliLogCount', sliceEventsAfterClear(lastState.client.events, clearedClientKey));
      }
      renderFullLog();
      showToast('Visualização de logs limpa');
    }

    function togglePause() {
      paused = !paused;
      const btn = document.getElementById('pauseBtn');
      const lbl = document.getElementById('pauseBtnLabel');
      btn.classList.toggle('btn-warn', paused);
      lbl.textContent = paused ? 'Retomar' : 'Pausar';
      showToast(paused ? 'Atualização da interface pausada' : 'Atualização da interface retomada');
      if (!paused) fetchState(true);
    }

    // ==================== MODAL NOVA TAG ====================
    function openNewTagModal() {
      document.getElementById('newTagModal').classList.add('open');
      setTimeout(() => document.getElementById('newTagName').focus(), 40);
    }
    function closeNewTagModal() {
      document.getElementById('newTagModal').classList.remove('open');
    }
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') closeNewTagModal();
    });

    // ==================== API HELPER ====================
    async function apiPost(url, payload = {}) {
      const res = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || 'Erro na operação');
      return data;
    }

    // ==================== AÇÕES DO SERVIDOR (SIMULADOR) ====================
    async function writeAddress(address, value) {
      try {
        const data = await apiPost('/api/write', { address, value });
        showToast(`${data.address} = ${JSON.stringify(data.value)}`, 'ok');
        fetchState(true);
      } catch (err) {
        showToast('Erro: ' + err.message, 'err');
      }
    }

    function showResultStrip(id, text, isErr = false) {
      const el = document.getElementById(id);
      el.textContent = text;
      el.className = `result-strip show ${isErr ? 'err' : ''}`;
    }

    async function quickWrite() {
      const address = document.getElementById('quickAddr').value.trim();
      const value = document.getElementById('quickVal').value.trim();
      if (!address) return showToast('Informe um endereço PCCC', 'err');
      try {
        const data = await apiPost('/api/write', { address, value });
        showResultStrip('quickResult', `Forçado ${data.address} ← ${JSON.stringify(data.value)}`);
        showToast(`${data.address} = ${JSON.stringify(data.value)}`, 'ok');
        fetchState(true);
      } catch (err) {
        showResultStrip('quickResult', 'Erro: ' + err.message, true);
        showToast('Erro: ' + err.message, 'err');
      }
    }

    async function quickRead() {
      const address = document.getElementById('quickAddr').value.trim();
      if (!address) return showToast('Informe um endereço PCCC', 'err');
      try {
        const data = await apiPost('/api/read', { address });
        showResultStrip('quickResult', `Leitura local ${data.address} = ${JSON.stringify(data.value)}`);
      } catch (err) {
        showResultStrip('quickResult', 'Erro: ' + err.message, true);
      }
    }

    async function addTag() {
      const name = document.getElementById('newTagName').value.trim();
      const address = document.getElementById('newTagAddr').value.trim();
      const description = document.getElementById('newTagDesc').value.trim();
      const initRaw = document.getElementById('newTagInit').value.trim();
      if (!name || !address) return showToast('Informe nome e endereço PCCC', 'err');
      const payload = { name, address, description };
      if (initRaw !== '') payload.initial_value = initRaw;
      try {
        await apiPost('/api/tags', payload);
        document.getElementById('newTagName').value = '';
        document.getElementById('newTagAddr').value = '';
        document.getElementById('newTagDesc').value = '';
        document.getElementById('newTagInit').value = '';
        closeNewTagModal();
        showToast(`Tag ${name} (${address.toUpperCase()}) adicionada`, 'ok');
        fetchState(true);
      } catch (err) {
        showToast('Erro: ' + err.message, 'err');
      }
    }

    async function deleteTag(address) {
      try {
        await apiPost('/api/tags/delete', { address });
        showToast(`Tag ${address} removida`);
        fetchState(true);
      } catch (err) {
        showToast('Erro: ' + err.message, 'err');
      }
    }

    async function saveConfig() {
      try {
        await apiPost('/api/save');
        showToast('Valores salvos em tags_config.json', 'ok');
      } catch (err) {
        showToast('Erro: ' + err.message, 'err');
      }
    }

    // ==================== AÇÕES DO CLIENTE (CLP REAL) ====================
    function fillLocalSimulator() {
      document.getElementById('cliHost').value = '127.0.0.1';
      document.getElementById('cliPort').value = lastState ? lastState.eip_port : 44818;
      document.getElementById('cliSlot').value = '';
      showToast('Preenchido com o Simulador Local (127.0.0.1)', 'ok');
    }

    async function clientConnect() {
      const host = document.getElementById('cliHost').value.trim();
      const port = parseInt(document.getElementById('cliPort').value, 10) || 44818;
      const poll_interval_ms = parseInt(document.getElementById('cliInterval').value, 10) || 500;
      const slotRaw = document.getElementById('cliSlot').value.trim();
      const route_slot = slotRaw === '' ? null : parseInt(slotRaw, 10);

      if (!host) return showToast('Informe o IP do CLP Rockwell', 'err');
      const btn = document.getElementById('btnCliConnect');
      btn.disabled = true;
      btn.textContent = 'Conectando...';
      try {
        await apiPost('/api/client/connect', { host, port, poll_interval_ms, route_slot });
        showToast(`Conectado a ${host}:${port}`, 'ok');
        fetchState(true);
      } catch (err) {
        showToast('Falha na conexão: ' + err.message, 'err');
        fetchState(true);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Conectar';
      }
    }

    async function clientDisconnect() {
      try {
        await apiPost('/api/client/disconnect');
        showToast('Desconectado do CLP remoto');
        fetchState(true);
      } catch (err) {
        showToast('Erro: ' + err.message, 'err');
      }
    }

    async function toggleClientPolling() {
      if (!lastState || !lastState.client) return;
      const nextState = !lastState.client.polling_active;
      const poll_interval_ms = parseInt(document.getElementById('cliInterval').value, 10) || 500;
      try {
        await apiPost('/api/client/polling', { enabled: nextState, poll_interval_ms });
        showToast(nextState ? 'Polling ativado' : 'Polling pausado');
        fetchState(true);
      } catch (err) {
        showToast('Erro: ' + err.message, 'err');
      }
    }

    async function clientAddWatch() {
      const address = document.getElementById('cliNewAddr').value.trim();
      const name = document.getElementById('cliNewName').value.trim();
      const description = document.getElementById('cliNewDesc').value.trim();
      if (!address) return showToast('Informe um endereço PCCC (ex.: C5:0.ACC)', 'err');
      try {
        await apiPost('/api/client/watch', { address, name, description });
        document.getElementById('cliNewAddr').value = '';
        document.getElementById('cliNewName').value = '';
        document.getElementById('cliNewDesc').value = '';
        showToast(`Monitorando ${address.toUpperCase()}`, 'ok');
        fetchState(true);
      } catch (err) {
        showToast('Erro: ' + err.message, 'err');
      }
    }

    async function clientRemoveWatch(address) {
      try {
        await apiPost('/api/client/watch/delete', { address });
        showToast(`Removido da watchlist: ${address}`);
        fetchState(true);
      } catch (err) {
        showToast('Erro: ' + err.message, 'err');
      }
    }

    async function clientWriteAddress(address, value) {
      try {
        const data = await apiPost('/api/client/write', { address, value });
        showToast(`CLP ${data.address} ← ${JSON.stringify(data.value)} (${data.rtt_ms} ms)`, 'ok');
        fetchState(true);
      } catch (err) {
        showToast('Erro na escrita: ' + err.message, 'err');
        fetchState(true);
      }
    }

    async function clientQuickRead() {
      const address = document.getElementById('cliQuickAddr').value.trim();
      if (!address) return showToast('Informe um endereço PCCC', 'err');
      try {
        const data = await apiPost('/api/client/read', { address });
        showResultStrip('cliQuickResult', `CLP ${data.address} (${data.type}) = ${JSON.stringify(data.value)}  [${data.rtt_ms} ms]`);
        fetchState(true);
      } catch (err) {
        showResultStrip('cliQuickResult', 'Erro: ' + err.message, true);
        fetchState(true);
      }
    }

    async function clientQuickWrite() {
      const address = document.getElementById('cliQuickAddr').value.trim();
      const value = document.getElementById('cliQuickVal').value.trim();
      if (!address) return showToast('Informe um endereço PCCC', 'err');
      try {
        const data = await apiPost('/api/client/write', { address, value });
        showResultStrip('cliQuickResult', `Escrito em ${data.address} ← ${JSON.stringify(data.value)}  [${data.rtt_ms} ms]`);
        showToast(`CLP ${data.address} = ${JSON.stringify(data.value)}`, 'ok');
        fetchState(true);
      } catch (err) {
        showResultStrip('cliQuickResult', 'Erro: ' + err.message, true);
        fetchState(true);
      }
    }

    // ==================== MINI-GRÁFICOS (SPARKLINES) ====================
    function pushSpark(arr, val) {
      arr.push(Number.isFinite(val) ? Math.max(0, val) : 0);
      if (arr.length > SPARK_LEN) arr.shift();
    }

    function updateSparkHistories(data) {
      const s = data.stats || {};
      const c = data.client || {};
      const cs = c.stats || {};

      pushSpark(sparkHistory.srvClients, (data.clients || []).length);
      if (prevCounters) {
        pushSpark(sparkHistory.srvReads, Math.max(0, (s.reads || 0) - prevCounters.srvReads));
        pushSpark(sparkHistory.srvWrites, Math.max(0, (s.writes || 0) - prevCounters.srvWrites));
        pushSpark(sparkHistory.srvMask, Math.max(0, (s.masked_writes || 0) - prevCounters.srvMask));
        pushSpark(sparkHistory.cliReads, Math.max(0, (cs.reads || 0) - prevCounters.cliReads));
        pushSpark(sparkHistory.cliWrites, Math.max(0, (cs.writes || 0) - prevCounters.cliWrites));
        pushSpark(sparkHistory.cliErrors, Math.max(0, (cs.errors || 0) - prevCounters.cliErrors));
      }
      pushSpark(sparkHistory.cliRtt, c.connected && c.last_rtt_ms != null ? c.last_rtt_ms : 0);

      prevCounters = {
        srvReads: s.reads || 0,
        srvWrites: s.writes || 0,
        srvMask: s.masked_writes || 0,
        cliReads: cs.reads || 0,
        cliWrites: cs.writes || 0,
        cliErrors: cs.errors || 0,
      };
      renderAllSparklines();
    }

    function drawSparkline(svgId, pts, colorVar) {
      const svg = document.getElementById(svgId);
      if (!svg) return;
      const max = Math.max(...pts);
      const min = Math.min(...pts);
      const flat = max === min;
      const coords = pts.map((p, i) => {
        const x = (i / (pts.length - 1)) * 100;
        const y = flat ? 22 : (23 - ((p - min) / (max - min)) * 19);
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      }).join(' ');
      const area = `0,26 ${coords} 100,26`;
      const gradId = `g-${svgId}`;
      svg.innerHTML = `
        <defs>
          <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="${colorVar}" stop-opacity="0.22" />
            <stop offset="100%" stop-color="${colorVar}" stop-opacity="0" />
          </linearGradient>
        </defs>
        <polygon points="${area}" fill="url(#${gradId})" />
        <polyline points="${coords}" fill="none" stroke="${colorVar}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke" />
      `;
    }

    function renderAllSparklines() {
      drawSparkline('sparkClients', sparkHistory.srvClients, 'var(--ok)');
      drawSparkline('sparkReads', sparkHistory.srvReads, 'var(--sky)');
      drawSparkline('sparkWrites', sparkHistory.srvWrites, 'var(--warn)');
      drawSparkline('sparkMask', sparkHistory.srvMask, 'var(--purple)');
      drawSparkline('sparkCliRtt', sparkHistory.cliRtt, 'var(--ok)');
      drawSparkline('sparkCliReads', sparkHistory.cliReads, 'var(--sky)');
      drawSparkline('sparkCliWrites', sparkHistory.cliWrites, 'var(--warn)');
      drawSparkline('sparkCliErrors', sparkHistory.cliErrors, 'var(--err)');
    }

    // ==================== RENDERIZAÇÃO ====================
    const COPY_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></svg>';

    function renderTags(tags, forceRebuild = false) {
      const tbody = document.getElementById('tagsBody');
      const activeId = document.activeElement ? document.activeElement.id : null;

      let filtered = currentFilter === 'ALL' ? tags : tags.filter(t => t.type === currentFilter);
      if (tagSearchQuery) {
        filtered = filtered.filter(t =>
          (t.name || '').toLowerCase().includes(tagSearchQuery) ||
          (t.address || '').toLowerCase().includes(tagSearchQuery) ||
          (t.description || '').toLowerCase().includes(tagSearchQuery)
        );
      }

      if (!forceRebuild && activeId && activeId.startsWith('inp-')) {
        filtered.forEach(t => {
          const safeId = t.address.replace(/[^A-Za-z0-9]/g, '_');
          const srcEl = document.getElementById(`src-${safeId}`);
          if (srcEl) srcEl.innerHTML = `${escapeHtml(t.last_source)}<small>${escapeHtml(t.last_updated)}</small>`;
          const inpEl = document.getElementById(`inp-${safeId}`);
          if (inpEl && inpEl.id !== activeId) inpEl.value = t.value;
        });
        return;
      }

      if (!filtered.length) {
        tbody.innerHTML = `<tr><td colspan="6" style="text-align:center; color:var(--text-3); padding:28px;">Nenhuma tag encontrada para o filtro atual.</td></tr>`;
        return;
      }

      tbody.innerHTML = filtered.map(t => {
        const safeId = t.address.replace(/[^A-Za-z0-9]/g, '_');
        const safeAddr = escapeHtml(t.address);
        let controlHtml = '';

        if (t.type === 'BOOL') {
          controlHtml = `
            <label class="switch-wrap">
              <input type="checkbox" ${t.value ? 'checked' : ''} onchange="writeAddress('${safeAddr}', this.checked)">
              <span class="switch-track"></span>
              <span class="switch-lbl">${t.value ? '1 · ON' : '0 · OFF'}</span>
            </label>`;
        } else {
          const inputType = t.type === 'STRING' ? 'text' : 'number';
          const stepAttr = t.type === 'REAL' ? 'step="any"' : 'step="1"';
          const unit = inferUnit(t.name, t.description);
          controlHtml = `
            <div class="val-input">
              <input id="inp-${safeId}" type="${inputType}" ${stepAttr} value="${escapeHtml(t.value)}"
                     onkeydown="if(event.key==='Enter') writeAddress('${safeAddr}', this.value)" />
              ${unit ? `<span class="unit">${escapeHtml(unit)}</span>` : ''}
              <button onclick="writeAddress('${safeAddr}', document.getElementById('inp-${safeId}').value)">Forçar</button>
            </div>`;
        }

        return `
          <tr>
            <td>
              <div class="tag-name">${escapeHtml(t.name)}</div>
              ${t.description ? `<div class="tag-desc">${escapeHtml(t.description)}</div>` : ''}
            </td>
            <td><span class="addr">${safeAddr}</span></td>
            <td><span class="type ${typeBadgeClass(t.type)}">${escapeHtml(t.type)}</span></td>
            <td>${controlHtml}</td>
            <td id="src-${safeId}" class="src">${escapeHtml(t.last_source)}<small>${escapeHtml(t.last_updated)}</small></td>
            <td><button class="btn btn-sm btn-ghost" title="Remover tag" onclick="deleteTag('${safeAddr}')">✕</button></td>
          </tr>`;
      }).join('');
    }

    function renderClients(clients, eipPort) {
      const box = document.getElementById('clientsBox');
      if (!clients || !clients.length) {
        box.innerHTML = `
          <div class="empty-state">
            Nenhum cliente EtherNet/IP conectado.<br>
            Aponte um CLP Rockwell (MSG) ou cliente para a porta <strong class="mono">${eipPort}</strong>.
          </div>`;
        return;
      }
      box.innerHTML = clients.map(c => `
        <div class="client-item">
          <div class="avatar">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="4" y="4" width="16" height="16" rx="2"/><path d="M9 9h6v6H9z"/></svg>
          </div>
          <div class="client-main">
            <b>${escapeHtml(c.ip)}:${c.port}</b>
            <div>Sessão ${escapeHtml(c.session_handle)} · ativo ${escapeHtml(c.last_activity)}</div>
          </div>
          <div class="client-meta">
            <b>${fmtNum(c.packets)}</b>
            pacotes
          </div>
        </div>`).join('');
    }

    function renderLogBox(boxId, countId, events) {
      const box = document.getElementById(boxId);
      const list = events || [];
      const countEl = document.getElementById(countId);
      if (countEl) countEl.textContent = `${list.length} ${list.length === 1 ? 'evento' : 'eventos'}`;
      if (!list.length) {
        box.innerHTML = '<div class="empty-state" style="border-top:0;">Nenhum evento registrado ainda.</div>';
        return;
      }
      box.innerHTML = list.map(e => `
        <div class="log-row">
          <span class="log-t">${escapeHtml((e.time || '').slice(0, 8))}</span>
          <span class="log-a a-${escapeHtml(e.action)}">${escapeHtml((e.action || '').replace('_', ' '))}</span>
          <span class="log-d">${escapeHtml(e.detail)} <em>· ${escapeHtml(e.source)}</em></span>
        </div>`).join('');
    }

    function renderFullLog() {
      if (!lastState) return;
      const srvEvents = sliceEventsAfterClear(lastState.events || [], clearedServerKey).map(e => ({ ...e, origin: 'SERVER' }));
      const cliEvents = sliceEventsAfterClear((lastState.client && lastState.client.events) || [], clearedClientKey).map(e => ({ ...e, origin: 'CLIENT' }));

      let combined = [];
      if (logSourceFilter === 'SERVER') combined = srvEvents;
      else if (logSourceFilter === 'CLIENT') combined = cliEvents;
      else combined = [...srvEvents, ...cliEvents].sort((a, b) => String(b.time || '').localeCompare(String(a.time || '')));

      if (logActionFilter !== 'ALL') {
        if (logActionFilter === 'WRITE') {
          combined = combined.filter(e => e.action === 'WRITE' || e.action === 'MASK_WRITE');
        } else if (logActionFilter === 'SESSION') {
          combined = combined.filter(e => ['CONNECT', 'DISCONNECT', 'SESSION', 'START'].includes(e.action));
        } else {
          combined = combined.filter(e => e.action === logActionFilter);
        }
      }

      if (logSearchQuery) {
        combined = combined.filter(e =>
          String(e.detail || '').toLowerCase().includes(logSearchQuery) ||
          String(e.source || '').toLowerCase().includes(logSearchQuery) ||
          String(e.action || '').toLowerCase().includes(logSearchQuery)
        );
      }

      document.getElementById('fullLogBadge').textContent = `${combined.length} ${combined.length === 1 ? 'evento' : 'eventos'}`;
      const box = document.getElementById('fullLogBox');
      if (!combined.length) {
        box.innerHTML = '<div class="empty-state" style="border-top:0;">Nenhum evento corresponde aos filtros selecionados.</div>';
        return;
      }

      box.innerHTML = combined.map(e => `
        <div class="log-row full-row">
          <span class="log-t">${escapeHtml(e.time)}</span>
          <span class="log-origin hide-sm ${e.origin === 'SERVER' ? 'orig-srv' : 'orig-cli'}">${e.origin === 'SERVER' ? 'SERVIDOR' : 'CLIENTE'}</span>
          <span class="log-a a-${escapeHtml(e.action)}">${escapeHtml((e.action || '').replace('_', ' '))}</span>
          <span class="log-t hide-sm">${escapeHtml(e.source)}</span>
          <span class="log-d">${escapeHtml(e.detail)}</span>
        </div>`).join('');
    }

    function formatClientValueCell(w) {
      if (w.last_error) {
        return `<span class="bool-pill err" title="${escapeHtml(w.last_error)}">ERRO</span><div style="font-size:11.5px; color:var(--err); margin-top:3px;">${escapeHtml(w.last_error)}</div>`;
      }
      if (w.value === null || w.value === undefined) {
        return '<span style="color:var(--text-3);">--</span>';
      }
      if (w.type === 'BOOL') {
        return `<span class="bool-pill ${w.value ? 'on' : 'off'}">${w.value ? '1 · TRUE' : '0 · FALSE'}</span>`;
      }
      return `<span class="live-val">${escapeHtml(w.value)}</span>`;
    }

    function renderClientWatchlist(items, connected, forceRebuild = false) {
      const tbody = document.getElementById('cliWatchBody');
      const activeId = document.activeElement ? document.activeElement.id : null;

      let filtered = items || [];
      if (cliSearchQuery) {
        filtered = filtered.filter(w =>
          (w.name || '').toLowerCase().includes(cliSearchQuery) ||
          (w.address || '').toLowerCase().includes(cliSearchQuery) ||
          (w.description || '').toLowerCase().includes(cliSearchQuery)
        );
      }

      if (!filtered.length) {
        tbody.innerHTML = '<tr><td colspan="7" style="color:var(--text-3); text-align:center; padding:26px;">Nenhum endereço na watchlist. Adicione endereços abaixo (ex.: C5:0.ACC, N7:0, B3:0/0).</td></tr>';
        return;
      }

      if (!forceRebuild && activeId && activeId.startsWith('cli-inp-')) {
        filtered.forEach(w => {
          const safeId = w.address.replace(/[^A-Za-z0-9]/g, '_');
          const valEl = document.getElementById(`cli-val-${safeId}`);
          const tsEl = document.getElementById(`cli-ts-${safeId}`);
          if (valEl) valEl.innerHTML = formatClientValueCell(w);
          if (tsEl) tsEl.textContent = w.last_updated || '--';
        });
        return;
      }

      tbody.innerHTML = filtered.map(w => {
        const safeId = w.address.replace(/[^A-Za-z0-9]/g, '_');
        const safeAddr = escapeHtml(w.address);
        const disAttr = connected ? '' : 'disabled';
        let writeControl = '';

        if (w.type === 'BOOL') {
          writeControl = `
            <label class="switch-wrap ${connected ? '' : 'disabled'}">
              <input type="checkbox" ${w.value ? 'checked' : ''} ${disAttr} onchange="clientWriteAddress('${safeAddr}', this.checked)">
              <span class="switch-track"></span>
              <span class="switch-lbl">${w.value ? '1 · ON' : '0 · OFF'}</span>
            </label>`;
        } else {
          const inputType = w.type === 'STRING' ? 'text' : 'number';
          const stepAttr = w.type === 'REAL' ? 'step="any"' : 'step="1"';
          writeControl = `
            <div class="val-input compact">
              <input id="cli-inp-${safeId}" type="${inputType}" ${stepAttr} placeholder="Valor" ${disAttr}
                     onkeydown="if(event.key==='Enter') clientWriteAddress('${safeAddr}', this.value)" />
              <button ${disAttr} onclick="clientWriteAddress('${safeAddr}', document.getElementById('cli-inp-${safeId}').value)">Escrever</button>
            </div>`;
        }

        return `
          <tr>
            <td>
              <div class="tag-name">${escapeHtml(w.name)}</div>
              ${w.description ? `<div class="tag-desc">${escapeHtml(w.description)}</div>` : ''}
            </td>
            <td><span class="addr">${safeAddr}</span></td>
            <td><span class="type ${typeBadgeClass(w.type)}">${escapeHtml(w.type)}</span></td>
            <td id="cli-val-${safeId}">${formatClientValueCell(w)}</td>
            <td>${writeControl}</td>
            <td id="cli-ts-${safeId}" class="mono" style="font-size:12px; color:var(--text-3);">${escapeHtml(w.last_updated || '--')}</td>
            <td><button class="btn btn-sm btn-ghost" title="Remover da watchlist" onclick="clientRemoveWatch('${safeAddr}')">✕</button></td>
          </tr>`;
      }).join('');
    }

    function renderClientTab(cli) {
      if (!cli) return;

      const navDot = document.getElementById('navClientDot');
      navDot.className = 'dot-sm' + (cli.connected ? ' ok' : '');

      const pill = document.getElementById('cliStatusPill');
      const statusTxt = document.getElementById('cliStatusText');
      if (cli.connected) {
        pill.className = 'status-pill ok';
        statusTxt.textContent = `Conectado · ${cli.host}:${cli.port}`;
      } else if (cli.last_error) {
        pill.className = 'status-pill err';
        statusTxt.textContent = 'Erro de conexão';
      } else {
        pill.className = 'status-pill muted';
        statusTxt.textContent = 'Desconectado';
      }

      document.getElementById('btnCliDisconnect').disabled = !cli.connected;
      const pollBtn = document.getElementById('btnCliPolling');
      pollBtn.disabled = !cli.connected;
      pollBtn.textContent = cli.polling_active ? 'Pausar polling' : 'Retomar polling';

      document.getElementById('cliPollBadge').textContent = cli.connected
        ? (cli.polling_active ? `Polling ativo a cada ${cli.poll_interval_ms} ms` : 'Polling pausado')
        : `Intervalo configurado: ${cli.poll_interval_ms} ms`;

      const banner = document.getElementById('cliBanner');
      if (cli.connected) {
        const id = cli.identity || {};
        const prod = id.product_name ? escapeHtml(id.product_name) : 'CLP EtherNet/IP PCCC';
        const rev = id.revision ? ` · Rev ${escapeHtml(id.revision)}` : '';
        const slotTxt = cli.route_slot !== null && cli.route_slot !== undefined ? ` · Slot ${cli.route_slot}` : ' · Direto';
        banner.className = 'banner ok';
        banner.innerHTML = `
          <div><strong>Conectado:</strong> ${prod} (<span class="mono">${escapeHtml(cli.host)}:${cli.port}</span>${slotTxt})</div>
          <div class="mono" style="font-size:12px;">Sessão ${escapeHtml(cli.session_handle)}${rev}</div>`;
      } else if (cli.last_error) {
        banner.className = 'banner err';
        banner.innerHTML = `<div><strong>Erro:</strong> ${escapeHtml(cli.last_error)}</div>`;
      } else {
        banner.className = 'banner info';
        banner.innerHTML = 'Informe o IP de um CLP Rockwell (ex.: MicroLogix 1100/1400 ou SLC 5/05) na porta 44818 e clique em Conectar.';
      }

      document.getElementById('cliKpiRtt').textContent =
        cli.last_rtt_ms !== null && cli.last_rtt_ms !== undefined ? `${cli.last_rtt_ms} ms` : '--';
      document.getElementById('cliKpiReads').textContent = fmtNum(cli.stats.reads);
      document.getElementById('cliKpiWrites').textContent = fmtNum(cli.stats.writes);
      document.getElementById('cliKpiErrors').textContent = fmtNum(cli.stats.errors);

      renderClientWatchlist(cli.watchlist, cli.connected);
      renderLogBox('cliLogBox', 'cliLogCount', sliceEventsAfterClear(cli.events, clearedClientKey));
    }

    function useRefAddress(addr, target) {
      if (target === 'server') {
        switchView('server');
        const el = document.getElementById('quickAddr');
        el.value = addr;
        el.focus();
        showToast(`Endereço ${addr} pronto para leitura no Simulador`);
      } else if (target === 'client') {
        switchView('client');
        const el = document.getElementById('cliNewAddr');
        el.value = addr;
        el.focus();
        showToast(`Endereço ${addr} preenchido na Watchlist`);
      } else {
        copyText(addr);
      }
    }

    function renderReferenceViews() {
      document.getElementById('cliRefQuick').innerHTML = PCCC_REF.map(r => `
        <div class="ref-cell" onclick="useRefAddress('${r.addr}', 'client')" title="Preencher na watchlist">
          <code>${r.addr}</code>
          <span>${r.short}</span>
        </div>`).join('');

      document.getElementById('refCardsGrid').innerHTML = PCCC_REF.map(r => `
        <div class="ref-card-item">
          <div class="ref-card-top">
            <code>${r.addr}</code>
            <span class="type ${typeBadgeClass(r.type)}">${r.type}</span>
          </div>
          <p>${r.desc}</p>
          <div class="ref-card-actions">
            <button class="btn btn-sm" onclick="useRefAddress('${r.addr}', 'copy')">Copiar</button>
            <button class="btn btn-sm" onclick="useRefAddress('${r.addr}', 'server')">Usar no Simulador</button>
            <button class="btn btn-sm btn-primary" onclick="useRefAddress('${r.addr}', 'client')">Monitorar no CLP</button>
          </div>
        </div>`).join('');
    }

    // ==================== POLLING DE ESTADO ====================
    async function fetchState(force = false) {
      if (paused && !force) return;
      try {
        const res = await fetch('/api/state');
        const data = await res.json();
        lastState = data;

        document.getElementById('plcName').textContent = data.plc_name;
        document.getElementById('srvPortText').textContent = `Ouvindo em TCP ${data.eip_port}`;
        document.getElementById('srvPortBadge').textContent = `TCP ${data.eip_port}`;
        document.getElementById('navServerCount').textContent = data.clients.length;

        const totalEv = (data.events ? data.events.length : 0) + (data.client && data.client.events ? data.client.events.length : 0);
        document.getElementById('navLogCount').textContent = totalEv;

        document.getElementById('ipChips').innerHTML = data.ips.map(ip => {
          const ep = `${ip}:${data.eip_port}`;
          return `<div class="endpoint" title="Clique para copiar ${escapeHtml(ep)}" onclick="copyText('${escapeHtml(ep)}')">
                    <span>${escapeHtml(ep)}</span>${COPY_ICON}
                  </div>`;
        }).join('');

        document.getElementById('kpiClients').textContent = fmtNum(data.clients.length);
        document.getElementById('kpiReads').textContent = fmtNum(data.stats.reads);
        document.getElementById('kpiWrites').textContent = fmtNum(data.stats.writes);
        document.getElementById('kpiMaskWrites').textContent = fmtNum(data.stats.masked_writes);

        updateSparkHistories(data);
        renderTags(data.tags);
        renderClients(data.clients, data.eip_port);
        renderLogBox('logBox', 'logCount', sliceEventsAfterClear(data.events, clearedServerKey));
        renderClientTab(data.client);
        if (currentView === 'logs') renderFullLog();
      } catch (err) {
        console.error(err);
      }
    }

    renderReferenceViews();
    renderAllSparklines();
    fetchState(true);
    setInterval(fetchState, 650);
  </script>
</body>
</html>
"""


class WebUIServer:
    """Servidor HTTP local que expõe a interface web v2 e API JSON (Servidor + Cliente PCCC)."""

    def __init__(
        self,
        memory: PCCCMemory,
        eip_server: EIPPCCCServer,
        client_manager: Optional[PCCCClientManager] = None,
        host: str = "0.0.0.0",
        port: int = 8080,
    ):
        self.memory = memory
        self.eip_server = eip_server
        self.client_manager = client_manager if client_manager is not None else PCCCClientManager()
        self.host = host
        self.port = port
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def bound_port(self) -> int:
        if self._httpd:
            return self._httpd.server_address[1]
        return self.port

    def start(self) -> None:
        memory = self.memory
        eip_server = self.eip_server
        client_manager = self.client_manager

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                # Silencia logs de polling HTTP no terminal para manter o log PCCC limpo
                return

            def _send_json(self, payload: Dict[str, Any], status: int = HTTPStatus.OK) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)

            def _read_json_body(self) -> Dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                return json.loads(raw.decode("utf-8"))

            def do_GET(self) -> None:
                if self.path == "/" or self.path.startswith("/?"):
                    raw = HTML_PAGE.encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                if self.path == "/api/state":
                    self._send_json(
                        {
                            "plc_name": eip_server.plc_name,
                            "eip_port": eip_server.bound_port,
                            "ips": get_local_ipv4_addresses(),
                            "stats": dict(memory.stats),
                            "clients": eip_server.get_clients_snapshot(),
                            "tags": memory.get_tags_snapshot(),
                            "events": memory.get_events(120),
                            "client": client_manager.get_state_snapshot(),
                        }
                    )
                    return

                if self.path == "/api/client/state":
                    self._send_json(client_manager.get_state_snapshot())
                    return

                self._send_json({"error": "Rota não encontrada"}, HTTPStatus.NOT_FOUND)

            def do_POST(self) -> None:
                try:
                    # ---- Rotas do Simulador (Servidor Local) ----
                    if self.path == "/api/write":
                        body = self._read_json_body()
                        addr = str(body["address"])
                        val = memory.set_value_by_address(addr, body["value"], source="WEB")
                        self._send_json({"ok": True, "address": addr.upper(), "value": val})
                        return

                    if self.path == "/api/read":
                        body = self._read_json_body()
                        addr = str(body["address"])
                        val = memory.get_value_by_address(addr)
                        self._send_json({"ok": True, "address": addr.upper(), "value": val})
                        return

                    if self.path == "/api/tags":
                        body = self._read_json_body()
                        tag = memory.add_tag(
                            name=str(body["name"]),
                            address=str(body["address"]),
                            description=str(body.get("description", "")),
                            initial_value=body.get("initial_value"),
                        )
                        self._send_json({"ok": True, "tag": tag})
                        return

                    if self.path == "/api/tags/delete":
                        body = self._read_json_body()
                        removed = memory.remove_tag(str(body["address"]))
                        self._send_json({"ok": True, "removed": removed})
                        return

                    if self.path == "/api/save":
                        saved = memory.save_config()
                        self._send_json({"ok": True, "path": str(saved) if saved else None})
                        return

                    # ---- Rotas do Cliente (CLP Remoto) ----
                    if self.path == "/api/client/connect":
                        body = self._read_json_body()
                        state = client_manager.connect(
                            host=str(body.get("host", "")),
                            port=int(body.get("port", 44818)),
                            poll_interval_ms=int(body.get("poll_interval_ms", 500)),
                            timeout=float(body.get("timeout", 3.0)),
                            route_slot=body.get("route_slot"),
                        )
                        self._send_json({"ok": True, "client": state})
                        return

                    if self.path == "/api/client/disconnect":
                        client_manager.disconnect()
                        self._send_json({"ok": True, "client": client_manager.get_state_snapshot()})
                        return

                    if self.path == "/api/client/polling":
                        body = self._read_json_body()
                        state = client_manager.set_polling(
                            enabled=bool(body.get("enabled", True)),
                            poll_interval_ms=body.get("poll_interval_ms"),
                        )
                        self._send_json({"ok": True, "client": state})
                        return

                    if self.path == "/api/client/watch":
                        body = self._read_json_body()
                        state = client_manager.add_watch(
                            address=str(body["address"]),
                            name=str(body.get("name", "")),
                            description=str(body.get("description", "")),
                        )
                        self._send_json({"ok": True, "client": state})
                        return

                    if self.path == "/api/client/watch/delete":
                        body = self._read_json_body()
                        state = client_manager.remove_watch(str(body["address"]))
                        self._send_json({"ok": True, "client": state})
                        return

                    if self.path == "/api/client/read":
                        body = self._read_json_body()
                        res = client_manager.read_once(str(body["address"]))
                        self._send_json({"ok": True, **res})
                        return

                    if self.path == "/api/client/write":
                        body = self._read_json_body()
                        res = client_manager.write_once(str(body["address"]), body["value"])
                        self._send_json({"ok": True, **res})
                        return

                    self._send_json({"error": "Rota não encontrada"}, HTTPStatus.NOT_FOUND)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

        self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="web-ui-v2-server", daemon=True)
        self._thread.start()
        logger.info("Interface Web v2 ativa em http://%s:%d", self.host, self.bound_port)

    def stop(self) -> None:
        self.client_manager.disconnect(silent=True)
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        logger.info("Interface Web v2 encerrada.")
