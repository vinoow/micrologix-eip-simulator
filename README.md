# Simulador & Cliente CLP Rockwell (EtherNet/IP PCCC) em Python

Ferramenta educacional em **Python puro** (sem dependências externas) que implementa os dois lados do protocolo **EtherNet/IP + CIP Execute PCCC (`0x4B`)** utilizado em CLPs Rockwell **MicroLogix (1100 / 1400)** e **SLC 5/05**:

- **Modo Simulador (Servidor TCP `:44818`)**: emula as tabelas de memória de um CLP Rockwell (`O`, `I`, `S`, `B`, `T`, `C`, `R`, `N`, `F`, `L`, `ST`), aceitando leituras e escritas de CLPs reais (via instrução `MSG`), supervisórios, gateways ou clientes EtherNet/IP.
- **Modo Cliente (Originator)**: conecta-se diretamente a um CLP Rockwell real (ou ao próprio simulador) na porta `44818` para ler, monitorar em tempo real e escrever endereços PCCC, tanto pela **Interface Web** quanto por **linha de comando (CLI)** ou scripts Python.

---

## 1. Requisitos e Execução

Requer apenas **Python 3.10+** (nenhum `pip install` é necessário).

```powershell
python server.py
```

Para ver logs detalhados de cada pacote recebido no terminal:

```powershell
python server.py --verbose
```

Ao iniciar, o programa exibe os **IPs de rede da máquina** e abre:
- **Servidor EtherNet/IP PCCC:** porta TCP `44818`
- **Interface Web (Servidor + Cliente):** `http://localhost:8080`

> **Dica (RSLinx):** se o serviço RSLinx / FactoryTalk Linx estiver rodando no mesmo PC, ele costuma ocupar a porta `44818`. Para testes com CLP real apontando para a porta padrão, pare o RSLinx; para testes em porta alternativa, use `python server.py --eip-port 44819`.

---

## 2. Firewall do Windows (Comunicação em Rede / Bancada)

Para receber conexões de um CLP físico ou de outra máquina na rede local, libere as portas TCP **44818** e **8080** no PowerShell **como Administrador**:

```powershell
New-NetFirewallRule -DisplayName "Simulador Rockwell EtherNet/IP PCCC" -Direction Inbound -Protocol TCP -LocalPort 44818 -Action Allow
New-NetFirewallRule -DisplayName "Simulador Rockwell Web UI" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow
```

---

## 3. Como Usar

### A) Modo Simulador (Servidor PCCC)
Use a aba **Simulador (Servidor PCCC)** em `http://localhost:8080` para monitorar/forçar tags locais, ver clientes conectados e acompanhar o log de pacotes.

**Exemplo com CLP Rockwell real (ex.: MicroLogix 1100B) via instrução `MSG` no RSLogix 500:**
- **Channel:** `1 (Integral)` (Ethernet)
- **Communication Command:** `500CPU Read` ou `500CPU Write`
- **MultiHop:** `Yes` *(obrigatório para usar EtherNet/IP na porta `44818`)* — na aba *MultiHop*, informe o **IP do PC** em `To Address`.
- **Target Data Table Address:** ex. `N7:0`, `B3:0`, `F8:0`.

### B) Modo Cliente (Leitura e Escrita em CLP Real)
1. **Pela Interface Web:** abra a aba **Cliente (CLP Real)**, informe o IP do CLP (ex.: `192.168.0.10`), a porta (`44818`) e clique em **Conectar**.
   - Adicione endereços à **Watchlist** (ex.: `C5:0.ACC`, `T4:0.ACC`, `T4:0/DN`, `N7:0`, `B3:0/0`, `F8:0`) para monitorar em tempo real e escrever novos valores.
   - Sem um CLP físico na bancada, clique em **Testar no Simulador Local** (`127.0.0.1`) para testar o cliente contra o próprio simulador.

2. **Pela linha de comando (CLI):**
   ```powershell
   # Consultar identidade do CLP (ListIdentity)
   python eip_pccc_client.py 192.168.0.10 --identity

   # Leitura pontual de um ou mais enderecos
   python eip_pccc_client.py 192.168.0.10 --read C5:0.ACC N7:0 B3:0/0

   # Escrita em um endereco
   python eip_pccc_client.py 192.168.0.10 --write N7:0 1500

   # Monitoramento continuo (polling a cada 0.5s)
   python eip_pccc_client.py 192.168.0.10 --watch C5:0.ACC T4:0.ACC --interval 0.5
   ```

3. **Importando em scripts Python da disciplina:**
   ```python
   from eip_pccc_client import EIPPCCCClient

   with EIPPCCCClient("192.168.0.10", port=44818) as plc:
       print(plc.list_identity())
       print("Contador:", plc.read("C5:0.ACC"))
       plc.write("N7:0", 1200)
       plc.write("B3:0/0", True)
   ```

---

## 4. Análise de Pacotes no Wireshark

Para inspecionar o tráfego EtherNet/IP / CIP / PCCC na bancada:
- **Display Filter:** `enip || tcp.port == 44818`
- **Sequência típica observada:** `RegisterSession (0x0065)` → `ListIdentity (0x0063)` → `SendRRData (0x006F)` com serviço CIP `Execute PCCC (0x4B)` contendo comandos PCCC `0x0F` (`0xA2` leitura, `0xAA` escrita, `0xAB` escrita de bit com máscara).

---

## 5. Endereços PCCC Suportados

| Exemplo | Tipo | Descrição |
| --- | --- | --- |
| `B3:0/0` | `BOOL` | Bit individual em arquivo Binary |
| `N7:0` | `INT` (16-bit) | Inteiro com sinal |
| `F8:0` | `REAL` (32-bit) | Ponto flutuante IEEE-754 |
| `L9:0` | `DINT` (32-bit) | Inteiro longo com sinal |
| `T4:0.ACC` / `T4:0.PRE` / `T4:0/DN` | `TIMER` | Acumulador, preset e bits (`EN`, `TT`, `DN`) |
| `C5:0.ACC` / `C5:0.PRE` / `C5:0/DN` | `COUNTER` | Acumulador, preset e bits (`CU`, `CD`, `DN`, `OV`, `UN`) |
| `ST10:0` | `STRING` | Texto (até 82 caracteres no formato SLC/MicroLogix) |
| `I:0/0` / `O:0/0` | `BOOL` / `WORD` | Entradas e saídas digitais |

As tags iniciais do simulador ficam em `tags_config.json` e podem ser editadas diretamente ou pela Interface Web.

---

## 6. Estrutura de Arquivos e Testes

- `server.py` — Ponto de entrada principal (sobe Servidor EtherNet/IP `:44818` e Interface Web `:8080`).
- `eip_pccc_server.py` — Servidor EtherNet/IP + CIP (`0x4B`, `0x52`, `0x54`, `0x4E`) + PCCC (`0xA2`/`0xA1`, `0xAA`/`0xA9`, `0xAB`).
- `eip_pccc_client.py` — Cliente EtherNet/IP PCCC reutilizável (classe `EIPPCCCClient`, gerenciador de polling `PCCCClientManager` e CLI).
- `pccc_memory.py` — Banco de memória PCCC thread-safe e parser de endereços.
- `web_ui.py` — Interface Web em tempo real com abas **Simulador (Servidor)** e **Cliente (CLP Real)**.
- `tags_config.json` — Configuração das tabelas de dados e tags iniciais do simulador.
- `test_pccc_client.py` — Suíte de testes automatizados (servidor, cliente e API Web).

Para executar os testes automatizados:

```powershell
python -m unittest test_pccc_client.py -v
```
