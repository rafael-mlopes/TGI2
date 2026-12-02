import os
import sys
import json
import time
import random
import uuid
from datetime import datetime, timedelta
from LibDB import GerenciadorBanco
from LibFlask import ligarServidorWeb

if getattr(sys, 'frozen', False):
    fDirAtual = os.path.dirname(sys.executable)
else:
    fDirAtual = os.path.dirname(os.path.abspath(__file__))

cNomeScript = os.path.splitext(os.path.basename(__file__))[0].capitalize()

fAliasOrigem = "[TELEMETRIA_E2E]"
fArquivoCfg = os.path.join(fDirAtual, "config.ini")
fJsonOrigemStr = ""

if os.path.exists(fArquivoCfg):
    fDentroOrigem = False

    try:
        with open(fArquivoCfg, "r", encoding="utf-8", errors="ignore") as f:
            for linha in f:
                linha = linha.strip()
                if not linha:
                    continue

                if linha.startswith("[") and linha.endswith("]"):
                    fDentroOrigem = (linha == fAliasOrigem)
                    continue

                if fDentroOrigem and linha.upper().startswith("CLPJS="):
                    fJsonOrigemStr = linha.split("=", 1)[1].strip()

    except Exception as e:
        print(f"** Erro inesperado ao ler o config.ini: {e}")
        sys.exit()
else:
    print("Arquivo config.ini não encontrado.")
    sys.exit()

if fJsonOrigemStr == "":
    print("Script interrompido: Faltou a configuração do banco no config.ini.")
    sys.exit()

try:
    print("Iniciando conexão com o banco de dados (MySQL)...")

    cDadosOrigem = json.loads(fJsonOrigemStr.replace("'", '"').replace("\\", "\\\\"))
    cDadosMqtt = cDadosOrigem.get("dbMqtt", {})
    cLogDetalhado = cDadosOrigem.get("LogDetalhado", False)

    if not cDadosMqtt:
        print("** Erro: Estrutura do JSON incompleta. Faltando dbMqtt.")
        sys.exit()

    fChaveInt: int = random.randint(1, 999999)
    dbMqtt = GerenciadorBanco(
        nHostBanco=cDadosMqtt['hDB'],
        nNomeBanco=cDadosMqtt['db'],
        nUsuarioBanco=cDadosMqtt['uDB'],
        nSenhaBanco=cDadosMqtt['pDB'],
        nNomeProjeto="INTERPRETADOR_TGI",
        nChaveInt=fChaveInt,
        nSistemaLog=cNomeScript
    )

    print("Conexão instanciada com sucesso!")

except Exception as e:
    print(f"** Erro ao instanciar o banco: {e}")
    sys.exit()

cCacheMaquinasMemoria = {}
cColunasAcomp = [
    "SEQ_TAREFA", "MAQUINA", "IDJOB", "VELMEDCURTA", "VELMEDGLOBAL", "VELATUAL",
    "CICLOMED", "CICLOATUAL", "QTDSETUP", "QTDLIQ", "QTDBRUTA", "QTDREFUGO",
    "TMPEXEC", "TMPPREP", "TMPBONS", "TMPPARADO", "TMPTOTAL", "TMPREST",
    "MAQATIVA", "BTNCONTAGEM", "OEEDISP", "OEEDESEMP", "OEEQUALID", "OEETOTAL"
]

cOcorrenciasJaProcessadas = set()
cSeqCodstrEnv = 0


def gerarCodstrEnv(nData: datetime) -> str:
    global cSeqCodstrEnv
    cSeq = cSeqCodstrEnv
    cSeqCodstrEnv = (cSeqCodstrEnv + 1) % 1000
    return f"{nData.strftime('%Y%m%d%H%M%S')}{nData.strftime('%f')[:3]}{cSeq:03d}"


def carregarEstadoInicial():
    """Restaura o cache de máquinas ativas (CLP_MACOMP) e ocorrências já enfileiradas (CLP_MMSGENV)."""
    cCursor = None
    try:
        cConexao = dbMqtt.obterConexao()
        cConexao.commit()
        cCursor = cConexao.cursor()

        cSqlCache = f"""
            SELECT {', '.join('A.' + col for col in cColunasAcomp)}
            FROM CLP_MACOMP A
            INNER JOIN CLP_CEQP E ON A.MAQUINA = E.MAQUINA AND E.ATIVO = 'S'
        """
        cCursor.execute(cSqlCache)
        for linha in cCursor.fetchall():
            cDadosMaq = dict(zip(cColunasAcomp, linha))
            cChave = f"{cDadosMaq['SEQ_TAREFA']}|{cDadosMaq['MAQUINA']}|{cDadosMaq['IDJOB'] or ''}"
            cCacheMaquinasMemoria[cChave] = cDadosMaq

        if cCacheMaquinasMemoria:
            dbMqtt.printLog(f"Cache inicial carregado da CLP_MACOMP: {len(cCacheMaquinasMemoria)} máquina(s).")

        cSqlEnv = """
            SELECT E.SEQ_TAREFA, T.MEMJS
            FROM CLP_MMSGENV E
            INNER JOIN CLP_MMSGENVT T ON E.CODSTR = T.CODSTR
            WHERE E.EXCLUIR = 'N'
        """
        cCursor.execute(cSqlEnv)
        for seqTar, memJs in cCursor.fetchall():
            try:
                cPayload = json.loads(memJs)
                cIdOcor = cPayload.get("id_ocorrencia")
                if cIdOcor is not None:
                    cOcorrenciasJaProcessadas.add((int(seqTar), int(cIdOcor)))
            except Exception:
                continue

        if cOcorrenciasJaProcessadas:
            dbMqtt.printLog(f"Histórico de ocorrências reconstruído: {len(cOcorrenciasJaProcessadas)} registro(s).")

    except Exception as e:
        dbMqtt.printLog(f"Aviso ao restaurar estado inicial: {e}")
    finally:
        if cCursor:
            try:
                cCursor.close()
            except Exception:
                pass


def processarOcorrencias(cUltimaVerificacao):
    cConexao = None
    cCursor = None
    cNovaUltimaVerificacao = cUltimaVerificacao.replace(microsecond=0)

    try:
        cConexao = dbMqtt.obterConexao()
        cConexao.commit()
        cCursor = cConexao.cursor()

        cSqlBusca = """
            SELECT
                M.SEQ_OCORRE, M.INICIO, M.CODTPOCOR, M.SEQ_TAREFA,
                C.EMPRESA, C.NUMPED, C.NUMITEM, C.NUMTIRAG, T.MAQUINA
            FROM AG_MOCOR M
            LEFT JOIN AG_MTARC C ON M.SEQ_TAREFA = C.SEQ_TAREFA
            LEFT JOIN AG_MTAR T ON M.SEQ_TAREFA = T.SEQ_TAREFA
            WHERE M.INICIO >= %s
            ORDER BY M.INICIO ASC, M.SEQ_OCORRE ASC
        """
        cCursor.execute(cSqlBusca, (cNovaUltimaVerificacao,))
        cOcorrencias = cCursor.fetchall()

        cNovasOcorrencias = [
            ocor for ocor in cOcorrencias
            if (int(ocor[3]), int(ocor[0])) not in cOcorrenciasJaProcessadas
        ]

        if not cNovasOcorrencias:
            return cNovaUltimaVerificacao

        cAgora = datetime.now()

        cSqlInsertEnv = """
            INSERT INTO CLP_MMSGENV (CODSTR, SEQ_TAREFA, MAQUINA, IDJOB, DTI, JAENVIOU, EXCLUIR, TOPICOCPL)
            VALUES (%s, %s, %s, %s, %s, 'N', 'N', %s)
        """
        cSqlInsertEnvT = "INSERT INTO CLP_MMSGENVT (CODSTR, IDMSGMQTT, MEMJS) VALUES (%s, %s, %s)"

        cMsgSucesso = 0
        cParesCommitados = []
        cMaiorData = cNovaUltimaVerificacao

        for ocor in cNovasOcorrencias:
            cSeqOcorrencia = int(ocor[0])
            cDataOcorrencia = ocor[1]
            cTipoOcorrencia = int(ocor[2]) if ocor[2] else 2
            cSeqTarefa = int(ocor[3]) if ocor[3] else 0
            cNumOs = f"{ocor[4] or ''}{ocor[5] or ''}{ocor[6] or ''}{ocor[7] or ''}"
            cNumeroOs = cNumOs if cNumOs else f"JOB-{10000 + cSeqTarefa}"

            try:
                cMaquina = int(ocor[8]) if ocor[8] else cSeqTarefa
            except ValueError:
                cMaquina = cSeqTarefa

            cCodstr = gerarCodstrEnv(cAgora)
            cIdMqtt = str(uuid.uuid4())
            cTopico = f"Tgi/BR_SP/Planta1/Ocorrencia/{cMaquina}"

            cDictPayload = {
                "id_ocorrencia": cSeqOcorrencia,
                "maquina": cMaquina,
                "job_id": cNumeroOs,
                "descricao": cTipoOcorrencia,
                "data_hora_falha": cDataOcorrencia.strftime("%Y-%m-%d %H:%M:%S"),
                "tipo_mensagem": "ocorrencia_nova"
            }

            cJson = json.dumps(cDictPayload)

            cCursor.execute(cSqlInsertEnv, (cCodstr, cSeqTarefa, cMaquina, cNumeroOs, cAgora, cTopico))
            cCursor.execute(cSqlInsertEnvT, (cCodstr, cIdMqtt, cJson))

            cParesCommitados.append((cSeqTarefa, cSeqOcorrencia))
            if cDataOcorrencia > cMaiorData:
                cMaiorData = cDataOcorrencia

            cMsgSucesso += 1

        cConexao.commit()
        for par in cParesCommitados:
            cOcorrenciasJaProcessadas.add(par)
        cNovaUltimaVerificacao = cMaiorData

        dbMqtt.printLog(f"> Sucesso: {cMsgSucesso} nova(s) ocorrência(s) enviada(s) para a fila CLP_MMSGENV!")

    except Exception as e:
        dbMqtt.printLog(f"** Erro ao processar AG_MOCOR: {e}")
        if cConexao:
            try:
                cConexao.rollback()
            except Exception:
                pass

    finally:
        if cCursor:
            try:
                cCursor.close()
            except Exception:
                pass
    return cNovaUltimaVerificacao


def processarMensagem():
    cConexaoMqtt = None
    cCursorMqtt = None
    try:
        cConexaoMqtt = dbMqtt.obterConexao()
        cConexaoMqtt.commit()
        cCursorMqtt = cConexaoMqtt.cursor()

        cSqlBuscaIds = """
            SELECT R.CODSTR, R.JALEU, R.EXCLUIR, R.DTI, R.SEQ_TAREFA, COALESCE(T.MAQUINA, R.MAQUINA) AS MAQUINA
            FROM CLP_MMSGREC R
            LEFT JOIN AG_MTAR T ON R.SEQ_TAREFA = T.SEQ_TAREFA
            WHERE R.JALEU = 'N'
              AND R.EXCLUIR = 'N'
              AND NOT EXISTS (SELECT 1 FROM CLP_MMSGRECL L WHERE R.CODSTR = L.CODSTR)
            ORDER BY R.DTI ASC, R.CODSTR ASC
            LIMIT 1000
        """

        cCursorMqtt.execute(cSqlBuscaIds)
        cRegistrosIds = cCursorMqtt.fetchall()

        if len(cRegistrosIds) == 0:
            dbMqtt.printLog("Nenhuma mensagem nova na fila de telemetria.")
            cConexaoMqtt.commit()
            return

        if cLogDetalhado:
            dbMqtt.printLog(f"\n Encontrada(s) {len(cRegistrosIds)} mensagem(ns) pendente(s). Lendo JSONS...")

        cSqlBuscaJson = "SELECT IDMSGMQTT, MEMJS FROM CLP_MMSGRECT WHERE CODSTR = %s"

        cSqlInsertAcompH = """
            INSERT INTO CLP_MACOMPH
              (CODSTR, IDMSGMQTT, SEQ_TAREFA, MAQUINA, IDJOB, VELMEDCURTA, VELMEDGLOBAL, VELATUAL, CICLOMED, CICLOATUAL, QTDSETUP, QTDLIQ, QTDBRUTA, QTDREFUGO,
               TMPEXEC, TMPPREP, TMPBONS, TMPPARADO, TMPTOTAL, TMPREST, MAQATIVA, BTNCONTAGEM, OEEDISP, OEEDESEMP, OEEQUALID, OEETOTAL)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """

        cSqlInsertAcomp = """
            INSERT INTO CLP_MACOMP (
                SEQ_TAREFA, MAQUINA, IDJOB, VELMEDCURTA, VELMEDGLOBAL, VELATUAL,
                CICLOMED, CICLOATUAL, QTDSETUP, QTDLIQ, QTDBRUTA, QTDREFUGO,
                TMPEXEC, TMPPREP, TMPBONS, TMPPARADO, TMPTOTAL, TMPREST,
                MAQATIVA, BTNCONTAGEM, OEEDISP, OEEDESEMP, OEEQUALID, OEETOTAL
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
            ) ON DUPLICATE KEY UPDATE
                MAQUINA=VALUES(MAQUINA), IDJOB=VALUES(IDJOB), VELMEDCURTA=VALUES(VELMEDCURTA),
                VELMEDGLOBAL=VALUES(VELMEDGLOBAL), VELATUAL=VALUES(VELATUAL),
                CICLOMED=VALUES(CICLOMED), CICLOATUAL=VALUES(CICLOATUAL),
                QTDSETUP=VALUES(QTDSETUP), QTDLIQ=VALUES(QTDLIQ), QTDBRUTA=VALUES(QTDBRUTA), QTDREFUGO=VALUES(QTDREFUGO),
                TMPEXEC=VALUES(TMPEXEC), TMPPREP=VALUES(TMPPREP), TMPBONS=VALUES(TMPBONS), TMPPARADO=VALUES(TMPPARADO),
                TMPTOTAL=VALUES(TMPTOTAL), TMPREST=VALUES(TMPREST), MAQATIVA=VALUES(MAQATIVA), BTNCONTAGEM=VALUES(BTNCONTAGEM),
                OEEDISP=VALUES(OEEDISP), OEEDESEMP=VALUES(OEEDESEMP), OEEQUALID=VALUES(OEEQUALID), OEETOTAL=VALUES(OEETOTAL)
        """

        cSqlInsertLeitura = "INSERT INTO CLP_MMSGRECL (CODSTR, SEQ_TAREFA, MAQUINA, DTLEITURA) VALUES (%s, %s, %s, %s)"

        cMsgSucesso = 0
        cMsgErro = 0
        cAgora = datetime.now()

        cUltimoRegistro = {}
        cCachePendente = {}

        for reg in cRegistrosIds:
            cCodstr = reg[0]
            cSeqTarefa = reg[4]
            cMaquina = reg[5]

            cCursorMqtt.execute(cSqlBuscaJson, (cCodstr,))
            cResultadosJson = cCursorMqtt.fetchall()

            if cResultadosJson:
                cIdMsgMqtt = cResultadosJson[0][0]
                cJson = cResultadosJson[0][1]

                try:
                    cCursorMqtt.execute("SAVEPOINT sp_msg")
                    cDados = json.loads(cJson)

                    cIdJob = cDados.get("jobPlannerData_id", "")
                    cTmpJOB = f"{cSeqTarefa}|{cMaquina}|{cIdJob}"

                    cTrabalhoAtivo = 'S' if cDados.get("jobRunning") else 'N'
                    cBotaoContagem = 'S' if cDados.get("cntButton") else 'N'
                    cBlocoOee = cDados.get("oee", {})

                    cValoresInsert = (
                        cCodstr,
                        cIdMsgMqtt,
                        cSeqTarefa,
                        cMaquina,
                        cIdJob,
                        cDados.get("avgSpdShortTerm", 0.0),
                        cDados.get("averageSpeed", 0.0),
                        cDados.get("actualSpeed", 0.0),
                        cDados.get("averageCycle", 0.0),
                        cDados.get("actualCycle", 0.0),
                        cDados.get("setupCounter", 0.0),
                        cDados.get("netCnt", 0.0),
                        cDados.get("bruttoCnt", 0.0),
                        cDados.get("wasteCnt", 0.0),
                        cDados.get("runTime", 0.0),        # TMPEXEC
                        cDados.get("setupTime", 0.0),      # TMPPREP
                        cDados.get("goodsTime", 0.0),      # TMPBONS
                        cDados.get("stopTime", 0.0),       # TMPPARADO
                        cDados.get("elapsedTime", 0.0),    # TMPTOTAL
                        cDados.get("remainingTime", 0.0),  # TMPREST
                        cTrabalhoAtivo,
                        cBotaoContagem,
                        cBlocoOee.get("availability", 0.0),
                        cBlocoOee.get("performance", 0.0),
                        cBlocoOee.get("quality", 0.0),
                        cBlocoOee.get("oee", 0.0),
                    )

                    cValoresInsertAcomp = cValoresInsert[2:]

                    cCursorMqtt.execute(cSqlInsertAcompH, cValoresInsert)
                    cCursorMqtt.execute(cSqlInsertLeitura, (cCodstr, cSeqTarefa, cMaquina, cAgora))
                    cCursorMqtt.execute("RELEASE SAVEPOINT sp_msg")

                    cUltimoRegistro[cTmpJOB] = cValoresInsertAcomp
                    cCachePendente[cTmpJOB] = dict(zip(cColunasAcomp, cValoresInsertAcomp))
                    cMsgSucesso += 1

                except Exception as erroLote:
                    cMsgErro += 1
                    dbMqtt.printLog(f"** Erro ao processar Lote {cCodstr}: {erroLote}")
                    try:
                        cCursorMqtt.execute("ROLLBACK TO SAVEPOINT sp_msg")
                        cCursorMqtt.execute("RELEASE SAVEPOINT sp_msg")
                        cCursorMqtt.execute("UPDATE CLP_MMSGREC SET EXCLUIR = 'S' WHERE CODSTR = %s", (cCodstr,))
                        dbMqtt.printLog(f"[Quarentena] Mensagem {cCodstr} corrompida foi blindada e excluída da fila.")
                    except Exception as erroQuarentena:
                        dbMqtt.printLog(f"** Erro ao colocar {cCodstr} em quarentena: {erroQuarentena}")
                        cConexaoMqtt.rollback()
                        return
            else:
                cMsgErro += 1
                dbMqtt.printLog(f"[Quarentena] Mensagem {cCodstr} sem corpo JSON! Isolando...")
                try:
                    cCursorMqtt.execute("UPDATE CLP_MMSGREC SET EXCLUIR = 'S' WHERE CODSTR = %s", (cCodstr,))
                except Exception as erroQuarentena:
                    dbMqtt.printLog(f"** Erro ao isolar {cCodstr}: {erroQuarentena}")
                    cConexaoMqtt.rollback()
                    return

        if cUltimoRegistro or cMsgErro > 0:
            try:
                for valoresTupla in cUltimoRegistro.values():
                    cCursorMqtt.execute(cSqlInsertAcomp, valoresTupla)

                cConexaoMqtt.commit()

                for chave, dadosDict in cCachePendente.items():
                    cCacheMaquinasMemoria[chave] = dadosDict

            except Exception as e:
                dbMqtt.printLog(f"** Erro ao salvar estado atual: {e}")
                if cConexaoMqtt:
                    cConexaoMqtt.rollback()

        if cMsgSucesso > 0 or cMsgErro > 0:
            if cLogDetalhado:
                dbMqtt.printLog(f"Ciclo concluído: {cMsgSucesso} lote(s) processado(s) com sucesso | {cMsgErro} erro(s).")

    except Exception as e:
        dbMqtt.printLog(f"** Erro geral ao processar a telemetria: {e}")
        if cConexaoMqtt:
            try:
                cConexaoMqtt.rollback()
            except Exception:
                pass

    finally:
        if cCursorMqtt:
            try:
                cCursorMqtt.close()
            except Exception:
                pass


def iniciarServico():
    cTempoSemaforo = 30
    cDirProjeto = fDirAtual

    dbMqtt.printLog("=" * 60)
    dbMqtt.printLog(f"=== INICIANDO TgiBootInter - DATA: {datetime.now().strftime('%d/%m/%Y')} - VERSÃO MYSQL ===")
    dbMqtt.printLog("=" * 60)

    if not dbMqtt.verificaSemaforo(cTempoSemaforo, cDirProjeto):
        dbMqtt.printLog("Semáforo bloqueado por outra instância. Encerrando...")
        sys.exit()

    try:
        dbMqtt.printLog(f"Semáforo garantido por {cTempoSemaforo} minutos...")

        cHoraParada = datetime.now() + timedelta(minutes=cTempoSemaforo)
        cDataRastreadorOcorrencia = datetime.now() - timedelta(minutes=5)

        while datetime.now() < cHoraParada:
            processarMensagem()
            cDataRastreadorOcorrencia = processarOcorrencias(cDataRastreadorOcorrencia)
            time.sleep(5)

        dbMqtt.printLog("Tempo de ciclo finalizado. Preparando para reiniciar rotina.")

    except KeyboardInterrupt:
        dbMqtt.printLog("\nServiço finalizado pelo usuário")

    except Exception as e:
        dbMqtt.printLog(f"** Erro inesperado no motor do Interpretador: {e}")

    finally:
        dbMqtt.printLog("Liberando semáforo e fechando conexões...")
        dbMqtt.liberarSemaforo()
        dbMqtt.fecharConexao()

        dbMqtt.printLog("=" * 60)
        dbMqtt.printLog(f"=== TÉRMINO TgiBootInter - DATA: {datetime.now().strftime('%d/%m/%Y')} ===")
        dbMqtt.printLog("=" * 60)
        sys.exit()


if __name__ == "__main__":
    carregarEstadoInicial()
    ligarServidorWeb(dbMqtt, cCacheMaquinasMemoria)
    iniciarServico()