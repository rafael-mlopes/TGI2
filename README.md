# 🏭 Telemetria IIoT e Sistemas ERP via Protocolo MQTT

![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![MySQL](https://img.shields.io/badge/MySQL-8.0-4479A1?logo=mysql&logoColor=white)
![MQTT](https://img.shields.io/badge/MQTT-Eclipse%20Mosquitto-3C5280?logo=eclipsemosquitto&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

Arquitetura **End-to-End (E2E)** conteinerizada para **telemetria industrial em tempo real e apontamento bidirecional de produção**, conectando equipamentos de chão de fábrica (OT) a estruturas de sistemas ERP (TI) via protocolo **MQTT**.

> **Trabalho de Graduação Interdisciplinar II (TGI II)** — Ciência da Computação, Universidade Cruzeiro do Sul (2026).  
> 📄 [**Artigo Completo (PDF)**](docs/Full_Paper_TGI2_78.pdf) · 🖼️ [**Banner da Apresentação (PDF)**](docs/Banner_TGI_2_Grupo_78.pdf)

---

## 📌 Problema e Solução

Em ambientes industriais, o isolamento entre o chão de fábrica e o ERP faz com que a produção e as perdas dependam de apontamentos manuais, gerando atrasos e distorções no estoque. Na indústria gráfica, uma impressora offset **Manroland 700 Evolution Elite** atinge **16.000 folhas/hora** (~267 folhas/minuto): poucos minutos de atraso ao apontar um *Setup* ou uma *Suspensão* comprometem milhares de folhas nos indicadores de eficiência e refugo.

Este projeto implementa um **middleware IIoT bidirecional de baixo acoplamento** que:
- **Fluxo ascendente (OT → TI):** coleta a telemetria contínua das máquinas via MQTT, persiste o histórico em filas duráveis no MySQL, atualiza o estado em cache na memória RAM e exibe os indicadores de **OEE** em um painel web React.
- **Fluxo descendente (TI → OT):** permite que o operador aponte ocorrências (**Setup**, **Produção** ou **Suspensão**) pelo painel web, gravando no ERP (`AG_MOCOR`) e enviando o comando de volta à máquina via MQTT para separar automaticamente refugo de preparação e produção boa.

---

## 🖼️ Visão Geral da Interface e Arquitetura

### Arquitetura Bidirecional
![Arquitetura Bidirecional](docs/images/arquitetura.png)

### Painel Web (React 19 + Vite/Nginx)
| Visão Geral do Chão de Fábrica | Detalhamento e Terminal de Apontamento |
| :---: | :---: |
| ![Visão Geral](docs/images/dashboard-geral.png) | ![Detalhamento](docs/images/dashboard-detalhes.png) |

---

## ⚙️ Arquitetura e Serviços (6 Contêineres Docker)

Toda a infraestrutura é orquestrada via `docker-compose.yml`:

1. **`tgi_mysql` (MySQL 8.0 / InnoDB):** esquema de 14 tabelas divididas entre domínio do ERP (`AG_MTAR`, `AG_MOCOR`, `AG_MTARC`) e middleware de telemetria (`CLP_CEQP`, filas `CLP_MMSGREC`/`CLP_MMSGENV`, estado `CLP_MACOMP`, histórico `CLP_MACOMPH`, semáforo e logs).
2. **`tgi_mosquitto` (Eclipse Mosquitto):** broker MQTT centralizando telemetria (`jobRunData`) e comandos (`Ocorrencia`) na porta `1883`.
3. **`tgi_simulador` (`simuladorRoland700.py`):** simulador multimáquinas reativo da Manroland 700 EVO (parametrizável via `QTD_MAQUINAS`).
4. **`tgi_clp` (`TgiBootCLP.py` — Transceiver):** ponte assíncrona MQTT ↔ MySQL com filtros em memória para ignorar tarefas inativas sem consultar o banco.
5. **`tgi_inter` (`TgiBootInter.py` + `LibFlask.py`):** processa lotes de até 1.000 mensagens, persiste histórico/estado, traduz apontamentos do ERP em comandos MQTT e serve a API REST (Flask + Waitress) com **cache em memória RAM**.
6. **`tgi_front` (React 19 + Vite + Nginx):** dashboard responsivo com atualização automática, modo claro/escuro, indicador de conectividade do banco e terminal de apontamento.

### Destaques de Engenharia
- **Controle de concorrência:** semáforo distribuído em banco (`CLP_MSEMAF`) com expiração de registros obsoletos (30 min).
- **Resiliência e Quarentena:** cada mensagem é processada com *savepoints* transacionais; payloads inválidos são isolados (`EXCLUIR`) sem derrubar o lote válido.
- **QoS diferenciado:** comandos de apontamento usam **QoS 1** ponta a ponta (sem perda silenciosa); telemetria cumulativa usa assinatura em **QoS 0** para evitar sobrecarga.
- **Proteção ao banco relacional:** leituras do painel são atendidas a partir de um dicionário em RAM, evitando consultas periódicas diretas às tabelas de telemetria.

---

## 📊 Resultados Experimentais

Os testes foram conduzidos em ambiente conteinerizado variando o modo de operação e a carga de equipamentos simultâneos:

| Máquinas | Msgs MQTT/min | Disparo do lote (ms) | Processamento no Interpretador (ms) | CPU (% de 1 núcleo) | RAM Total (MB) |
| :---: | :---: | :---: | :---: | :---: | :---: |
| 1 | 20 | 0,23 | 3,7 | 0,36% | 218,3 |
| 10 | 200 | 0,82 | 15,5 | 0,87% | 218,9 |
| 25 | 500 | 1,51 | 29,5 | 1,80% | 221,2 |
| **50** | **1.000** | **1,90** | **53,9 (~1% do ciclo de 5s)** | **4,64%** | **224,0** |

- **Zero erros e fila vazia:** nenhuma mensagem foi perdida ou colocada em quarentena em todos os cenários.
- **Sincronização bidirecional validada:** comandos chegaram às máquinas em **9,4 s**, separando automaticamente **1.063 folhas de refugo** durante o modo *Setup*.
- **Ganho de cache na API:** redução de **~29%** no tempo médio de resposta (1,16 ms via cache vs. 1,64 ms via banco sob carga de 50 máquinas).

---

## 🚀 Como Executar Localmente

### Pré-requisitos
- [Docker Desktop](https://www.docker.com/products/docker-desktop/) instalado e em execução.

### 1. Subir a infraestrutura
Clone o repositório e execute na pasta onde está o `docker-compose.yml`:

```bash
git clone [https://github.com/rafael-mlopes/TGI2.git](https://github.com/rafael-mlopes/TGI2.git)
cd TGI2/Back_End
docker compose up -d --build
```

O banco de dados (`tgi_database`) é inicializado automaticamente pelo script `init.sql`.

### 2. Acessar as interfaces
- **Dashboard Web (React):** `http://localhost:8080`
- **Documentação da API (Swagger):** `http://localhost:5000/apidocs/`

### 3. Principais Endpoints da API REST
| Método | Rota | Descrição |
| :--- | :--- | :--- |
| `GET` | `/api/estado-maquinas` | Retorna o estado atual de todas as máquinas (via cache em RAM) |
| `GET` | `/api/consultaJob?seqTarefa=1&maquina=1&job=JOB-10001` | Detalhamento da tarefa (indica `origem: cache` ou `banco`) |
| `POST` | `/api/apontamento` | Registra uma ocorrência (`1` Setup, `2` Produção, `3` Suspensão) no ERP |

### 4. Comandos Úteis
```bash
# Acompanhar logs dos serviços em tempo real
docker compose logs -f tgi-simulador tgi-clp tgi-inter

# Rodar o simulador externamente (modo distribuído em outra máquina)
docker compose stop tgi-simulador
# Na segunda máquina:
# MQTT_BROKER=<IP_DO_SERVIDOR> QTD_MAQUINAS=3 python simuladorRoland700.py

# Parar mantendo os dados
docker compose stop

# Encerrar e resetar o banco de dados
docker compose down -v
```

---

## 🔮 Evoluções Futuras
- Substituição do *polling* do painel por **WebSockets / Server-Sent Events**.
- Autenticação de operadores (JWT) e comunicação cifrada (**TLS**) no broker MQTT.
- Gráficos de séries temporais a partir do histórico `CLP_MACOMPH`.
- Integração com CLPs físicos reais via **OPC-UA** ou **Modbus TCP**.

---

## 👥 Equipe

- **Rafael Mendes Martins Lopes** — [LinkedIn](https://linkedin.com/in/rafaelmendeslopes) · [GitHub](https://github.com/rafael-mlopes)
- **Pietro Danton Silveira** — [LinkedIn](https://linkedin.com/in/pietro-danton) · [GitHub](https://github.com/PietroDS1)
- **Vinicius Tadeu Silva dos Santos** — [LinkedIn](https://linkedin.com/in/vinicius-tadeu-b64245215) · [GitHub](https://github.com/vinni7g)

**Orientação:** Prof. Alexandre Miccheleti Lucena — Universidade Cruzeiro do Sul (Unicsul)
