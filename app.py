import hashlib
import hmac
import html
import io
import logging
import re
import secrets
import smtplib
import ssl
import threading
import time
import tomllib
from datetime import date, datetime
from email.message import EmailMessage
from pathlib import Path

import pandas as pd
import requests
import streamlit as st

import campanhas as cp
from estilo import aplicar_estilo, img_html
from senhas import conferir_senha, gerar_hash_senha

BASE_DIR = Path(__file__).resolve().parent
CLIENTES_TOTAIS = BASE_DIR / "coomum" / "clientes totais.csv"
CADASTRO_CLIENTE = BASE_DIR / "coomum" / "cadastro cliente.csv"
PRODUTOS = BASE_DIR / "coomum" / "produtos.csv"
PASTA_BASES = BASE_DIR / "bases"
CAMPANHAS_CSV = PASTA_BASES / str(date.today().year) / "campanhas" / "campanhas.csv"
APURACOES_DIR = PASTA_BASES / str(date.today().year) / "apuracoes"
HEADER_IMG = BASE_DIR / "imagens" / "banners" / "header.jpg"
FOOTER_IMG = BASE_DIR / "imagens" / "banners" / "footer.jpg"
BACKGROUND_IMG = BASE_DIR / "imagens" / "banners" / "background.jpg"
LOGO_COLORIDA = BASE_DIR / "imagens" / "marpe" / "Marpe Distribuidora colorida.png"
LOGO_BRANCA = BASE_DIR / "imagens" / "marpe" / "Marpe Distribuidora branca.png"
PROMOCOES_DIR = BASE_DIR / "imagens" / "promoções"
EXT_IMAGEM = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
CARROSSEL_SEG = 5

COD_NOVO_CLIENTE = "60999"
CADASTRO_COLUNAS = [
    "CODCLIENTE", "CNPJ", "NOME", "FANTASIA", "CIDADE", "BAIRRO",
    "ENDEREÇO", "TELEFONE", "EMAIL", "SENHA", "OBS",
]
CODIGO_VALIDADE_SEG = 15 * 60
CODIGO_REENVIO_SEG = 60
CODIGO_MAX_TENTATIVAS = 5

_lock_cadastro = threading.Lock()
log = logging.getLogger("marpe_star")

st.set_page_config(page_title="Marpe Star | Clube de Vantagens", page_icon="⭐", layout="wide")


# ---------------------------------------------------------------- utilidades
def so_digitos(valor) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def formatar_cnpj(digitos: str) -> str:
    d = so_digitos(digitos)
    if len(d) != 14:
        return d
    return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"


def cnpj_valido(cnpj: str) -> bool:
    d = so_digitos(cnpj)
    if len(d) != 14 or d == d[0] * 14:
        return False

    def digito(base: str, pesos: list[int]) -> str:
        resto = sum(int(n) * p for n, p in zip(base, pesos)) % 11
        return "0" if resto < 2 else str(11 - resto)

    p1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    dv1 = digito(d[:12], p1)
    dv2 = digito(d[:12] + dv1, [6] + p1)
    return d[12:] == dv1 + dv2


def email_valido(email: str) -> bool:
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email.strip()))


def validar_senha(senha: str) -> list[str]:
    erros = []
    if len(senha) < 8:
        erros.append("ter no mínimo 8 caracteres")
    if not re.search(r"\d", senha):
        erros.append("conter pelo menos um número")
    if not re.search(r"[A-Z]", senha):
        erros.append("conter pelo menos uma letra maiúscula")
    return erros


def limpar(valor) -> str:
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return ""
    return str(valor).strip()


# ---------------------------------------------------------------- dados
@st.cache_data(show_spinner="Carregando base de clientes...")
def carregar_clientes_totais() -> dict[str, dict]:
    df = pd.read_csv(CLIENTES_TOTAIS, sep=";", encoding="latin-1", dtype=str)
    df["CNPJ_DIG"] = df["CNPJ"].map(so_digitos)
    df = df[df["CNPJ_DIG"].str.len() > 0]
    # Em CNPJs duplicados, prioriza o cadastro ativo.
    df["_ativo"] = (df["SITUACAO"].fillna("").str.strip().str.lower() != "ativos").astype(int)
    df = df.sort_values("_ativo", kind="stable").drop_duplicates("CNPJ_DIG", keep="first")
    return {
        r["CNPJ_DIG"]: {
            "CODCLIENTE": limpar(r["CODCLIENTE"]),
            "NOME": limpar(r["NOME"]),
            "FANTASIA": limpar(r["FANTASIA"]),
            "CIDADE": limpar(r["CIDADE"]),
            "BAIRRO": limpar(r["BAIRRO"]),
            "ENDERECO": limpar(r["ENDERECO"]),
            "FONE1": limpar(r["FONE1"]) or limpar(r["CELULAR"]),
            "EMAIL": limpar(r["EMAIL"]),
        }
        for r in df.to_dict("records")
    }


def ler_cadastros() -> pd.DataFrame:
    if not CADASTRO_CLIENTE.exists() or CADASTRO_CLIENTE.stat().st_size == 0:
        return pd.DataFrame(columns=CADASTRO_COLUNAS)
    df = pd.read_csv(CADASTRO_CLIENTE, sep=";", encoding="utf-8-sig", dtype=str).fillna("")
    for col in CADASTRO_COLUNAS:
        if col not in df.columns:
            df[col] = ""
    return df


def buscar_cadastro(cnpj_dig: str) -> dict | None:
    df = ler_cadastros()
    achado = df[df["CNPJ"].map(so_digitos) == cnpj_dig]
    return None if achado.empty else achado.iloc[0].to_dict()


def salvar_cadastro(registro: dict) -> None:
    with _lock_cadastro:
        df = ler_cadastros()
        if (df["CNPJ"].map(so_digitos) == so_digitos(registro["CNPJ"])).any():
            raise ValueError("Este CNPJ já possui cadastro no Marpe Star.")
        novo = pd.DataFrame([{c: registro.get(c, "") for c in CADASTRO_COLUNAS}])
        df = pd.concat([df[CADASTRO_COLUNAS], novo], ignore_index=True)
        CADASTRO_CLIENTE.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(CADASTRO_CLIENTE, sep=";", encoding="utf-8-sig", index=False)


def atualizar_senha(cnpj_dig: str, senha_hash: str) -> None:
    atualizar_cadastro(cnpj_dig, {"SENHA": senha_hash})


def atualizar_cadastro(cnpj_dig: str, campos: dict) -> dict:
    """Atualiza os campos informados (nunca o CNPJ) e devolve o cadastro atualizado."""
    campos = {k: v for k, v in campos.items() if k in CADASTRO_COLUNAS and k != "CNPJ"}
    with _lock_cadastro:
        df = ler_cadastros()
        filtro = df["CNPJ"].map(so_digitos) == cnpj_dig
        if not filtro.any():
            raise ValueError("Cadastro não encontrado.")
        for col, valor in campos.items():
            df.loc[filtro, col] = valor
        df[CADASTRO_COLUNAS].to_csv(CADASTRO_CLIENTE, sep=";", encoding="utf-8-sig", index=False)
        return df[filtro].iloc[0].to_dict()


# ---------------------------------------------------------------- e-mail e códigos
class ErroEmail(Exception):
    pass


def mascarar_email(email: str) -> str:
    usuario, _, dominio = email.partition("@")
    visivel = usuario[:2] if len(usuario) > 2 else usuario[:1]
    return f"{visivel}{'*' * max(len(usuario) - len(visivel), 3)}@{dominio}"


def _secrets_secao(secao: str) -> dict:
    try:
        return dict(st.secrets[secao])
    except (KeyError, FileNotFoundError, st.errors.StreamlitSecretNotFoundError):
        pass
    # Fallback: secrets.toml dentro da pasta do app, mesmo se o streamlit for iniciado de outro diretório.
    local = BASE_DIR / ".streamlit" / "secrets.toml"
    if local.exists():
        with open(local, "rb") as f:
            return tomllib.load(f).get(secao, {})
    return {}


def _corpo_email(titulo: str, mensagem: str, codigo: str) -> tuple[str, str]:
    validade = CODIGO_VALIDADE_SEG // 60
    texto = (f"{titulo}\n\n{mensagem}\n\nSeu código: {codigo}\n\n"
             f"O código expira em {validade} minutos.\n"
             "Se você não solicitou, ignore este e-mail.\n\nMarpe Distribuidora")
    html = f"""\
<div style="font-family:Arial,sans-serif;max-width:520px;margin:auto;border-radius:12px;overflow:hidden;
            border:1px solid #e8ecf5">
  <div style="background:#0B1F4B;padding:20px;text-align:center;color:#fff;font-size:22px;font-weight:bold">
    MARPE <span style="color:#D4A437">STAR</span></div>
  <div style="padding:24px;color:#0B1F4B">
    <h2 style="margin-top:0">{titulo}</h2>
    <p>{mensagem}</p>
    <p style="text-align:center;margin:28px 0">
      <span style="display:inline-block;background:#f4f6fb;border:2px dashed #D4A437;border-radius:10px;
                   padding:12px 24px;font-size:30px;letter-spacing:8px;font-weight:bold">{codigo}</span></p>
    <p style="color:#5b6478;font-size:13px">O código expira em {validade} minutos.
       Se você não solicitou, ignore este e-mail.</p>
  </div>
  <div style="background:#D7182A;height:6px"></div>
</div>"""
    return texto, html


def _enviar_graph(cfg: dict, destino: str, assunto: str, html: str) -> None:
    """Envio via Microsoft Graph (OAuth, client credentials) - recomendado para Office 365."""
    token = requests.post(
        f"https://login.microsoftonline.com/{cfg['tenant_id']}/oauth2/v2.0/token",
        data={
            "client_id": cfg["client_id"],
            "client_secret": cfg["client_secret"],
            "scope": "https://graph.microsoft.com/.default",
            "grant_type": "client_credentials",
        },
        timeout=20,
    )
    token.raise_for_status()
    resp = requests.post(
        f"https://graph.microsoft.com/v1.0/users/{cfg['sender']}/sendMail",
        headers={"Authorization": f"Bearer {token.json()['access_token']}"},
        json={
            "message": {
                "subject": assunto,
                "body": {"contentType": "HTML", "content": html},
                "toRecipients": [{"emailAddress": {"address": destino}}],
            },
            "saveToSentItems": False,
        },
        timeout=20,
    )
    resp.raise_for_status()


def _enviar_smtp(cfg: dict, destino: str, assunto: str, texto: str, html: str) -> None:
    host, porta = cfg["host"], int(cfg.get("port", 587))
    usuario, senha = cfg["user"], cfg["password"]
    msg = EmailMessage()
    msg["Subject"] = assunto
    msg["From"] = cfg.get("sender", usuario)
    msg["To"] = destino
    msg.set_content(texto)
    msg.add_alternative(html, subtype="html")
    contexto = ssl.create_default_context()
    if porta == 465:
        with smtplib.SMTP_SSL(host, porta, context=contexto, timeout=20) as smtp:
            smtp.login(usuario, senha)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(host, porta, timeout=20) as smtp:
            smtp.starttls(context=contexto)
            smtp.login(usuario, senha)
            smtp.send_message(msg)


def enviar_email(destino: str, assunto: str, titulo: str, mensagem: str, codigo: str) -> None:
    """Envia pelo Microsoft Graph se [graph] estiver configurado; senão, por SMTP ([smtp])."""
    texto, html = _corpo_email(titulo, mensagem, codigo)
    graph, smtp = _secrets_secao("graph"), _secrets_secao("smtp")
    try:
        if graph:
            _enviar_graph(graph, destino, assunto, html)
        elif smtp:
            _enviar_smtp(smtp, destino, assunto, texto, html)
        else:
            raise ErroEmail("Envio de e-mail não configurado. Avise a equipe Marpe.")
    except KeyError as e:
        log.error("Configuração de e-mail incompleta: falta %s", e)
        raise ErroEmail("Envio de e-mail não configurado. Avise a equipe Marpe.") from e
    except (smtplib.SMTPException, OSError, requests.RequestException) as e:
        detalhe = getattr(getattr(e, "response", None), "text", "") or str(e)
        log.error("Falha ao enviar e-mail para %s: %s", destino, detalhe[:500])
        raise ErroEmail("Não foi possível enviar o e-mail agora. Tente novamente em instantes.") from e


def _hash_codigo(codigo: str, salt: bytes) -> bytes:
    return hmac.new(salt, codigo.encode(), hashlib.sha256).digest()


def emitir_codigo(chave: str, email: str, assunto: str, titulo: str, mensagem: str) -> None:
    """Gera e envia um código de 6 dígitos, guardando apenas o hash na sessão."""
    atual = st.session_state.get(chave)
    if atual and atual["email"] == email:
        espera = int(CODIGO_REENVIO_SEG - (time.time() - atual["enviado_em"]))
        if espera > 0:
            raise ErroEmail(f"Aguarde {espera}s para solicitar um novo código.")
    codigo = f"{secrets.randbelow(10**6):06d}"
    salt = secrets.token_bytes(16)
    enviar_email(email, assunto, titulo, mensagem, codigo)
    st.session_state[chave] = {
        "email": email, "salt": salt, "hash": _hash_codigo(codigo, salt),
        "enviado_em": time.time(), "tentativas": 0,
    }


def conferir_codigo(chave: str, codigo: str) -> str | None:
    """Retorna None se o código conferir; caso contrário, a mensagem de erro."""
    info = st.session_state.get(chave)
    if not info:
        return "Solicite um código primeiro."
    if time.time() - info["enviado_em"] > CODIGO_VALIDADE_SEG:
        info["tentativas"] = CODIGO_MAX_TENTATIVAS
        return "Código expirado. Solicite um novo código."
    if info["tentativas"] >= CODIGO_MAX_TENTATIVAS:
        return "Código bloqueado por excesso de tentativas. Solicite um novo código."
    if hmac.compare_digest(info["hash"], _hash_codigo(so_digitos(codigo), info["salt"])):
        st.session_state.pop(chave)
        return None
    info["tentativas"] += 1
    restantes = CODIGO_MAX_TENTATIVAS - info["tentativas"]
    return f"Código incorreto. Tentativas restantes: {restantes}."


# ---------------------------------------------------------------- layout
def passos(atual: int) -> None:
    nomes = ["CNPJ", "Dados", "Verificação", "Senha", "Concluído"]
    html = "".join(
        f'<div class="ms-passo {"ativo" if i == atual else "feito" if i < atual else ""}">{n}</div>'
        for i, n in enumerate(nomes)
    )
    # No mobile só 3 etapas cabem; desloca a faixa para manter a etapa atual centralizada.
    desloc = max(0, min(atual - 1, len(nomes) - 3))
    st.markdown(f'<div class="ms-passos"><div class="ms-passos-faixa" style="--desloc:{desloc}">{html}</div></div>',
                unsafe_allow_html=True)


def ir_para(etapa: int) -> None:
    st.session_state.etapa = etapa
    st.rerun()


# ---------------------------------------------------------------- telas de cadastro
def etapa_cnpj() -> None:
    passos(0)
    with st.form("form_cnpj"):
        cnpj = st.text_input("CNPJ da empresa", key="cad_cnpj", placeholder="00.000.000/0000-00", max_chars=18)
        enviar = st.form_submit_button("Continuar", type="primary", use_container_width=True)
    if not enviar:
        return

    dig = so_digitos(cnpj)
    if not cnpj_valido(dig):
        st.error("CNPJ inválido. Confira os números digitados.")
        return
    if buscar_cadastro(dig):
        st.warning("Este CNPJ já está cadastrado no Marpe Star. Volte para o login e entre com sua senha.")
        return

    base = carregar_clientes_totais().get(dig)
    st.session_state.cnpj = dig
    st.session_state.cliente_base = base
    st.session_state.dados = {
        "NOME": base["NOME"] if base else "",
        "FANTASIA": base["FANTASIA"] if base else "",
        "CIDADE": base["CIDADE"] if base else "",
        "BAIRRO": base["BAIRRO"] if base else "",
        "ENDERECO": base["ENDERECO"] if base else "",
        "FONE1": base["FONE1"] if base else "",
        "EMAIL": base["EMAIL"] if base else "",
    }
    ir_para(1)


def etapa_revisao() -> None:
    passos(1)
    base = st.session_state.cliente_base
    if base:
        st.markdown('<span class="ms-badge ok">✔ Cliente Marpe encontrado</span>', unsafe_allow_html=True)
        st.caption("Encontramos seus dados na nossa base. Revise e corrija o que for necessário.")
    else:
        st.markdown('<span class="ms-badge novo">Novo cliente</span>', unsafe_allow_html=True)
        st.caption("Não encontramos este CNPJ na nossa base. Preencha os dados da sua empresa.")

    d = st.session_state.dados
    with st.form("form_dados"):
        st.text_input("CNPJ", value=formatar_cnpj(st.session_state.cnpj), disabled=True, key="cad_cnpj_view")
        c1, c2 = st.columns(2)
        nome = c1.text_input("Razão social *", value=d["NOME"], key="cad_nome")
        fantasia = c2.text_input("Nome fantasia *", value=d["FANTASIA"], key="cad_fantasia")
        c3, c4 = st.columns(2)
        cidade = c3.text_input("Cidade *", value=d["CIDADE"], key="cad_cidade")
        bairro = c4.text_input("Bairro *", value=d["BAIRRO"], key="cad_bairro")
        endereco = st.text_input("Endereço *", value=d["ENDERECO"], key="cad_endereco")
        c5, c6 = st.columns(2)
        fone = c5.text_input("Telefone *", value=d["FONE1"], key="cad_fone", placeholder="(49) 99999-9999")
        email = c6.text_input("E-mail *", value=d["EMAIL"], key="cad_email", placeholder="contato@empresa.com.br")
        confirma = st.checkbox(key="cad_confirma", label="Confirmo que revisei e os dados acima estão corretos.")
        b1, b2 = st.columns(2)
        voltar = b1.form_submit_button("Voltar", use_container_width=True)
        avancar = b2.form_submit_button("Continuar", type="primary", use_container_width=True)

    if voltar:
        ir_para(0)
    if not avancar:
        return

    novos = {
        "NOME": nome.strip(), "FANTASIA": fantasia.strip(), "CIDADE": cidade.strip(),
        "BAIRRO": bairro.strip(), "ENDERECO": endereco.strip(), "FONE1": fone.strip(),
        "EMAIL": email.strip(),
    }
    st.session_state.dados = novos
    faltando = [k for k, v in novos.items() if not v]
    if faltando:
        st.error("Preencha todos os campos obrigatórios (*).")
    elif not email_valido(novos["EMAIL"]):
        st.error("Informe um e-mail válido.")
    elif len(so_digitos(novos["FONE1"])) < 10:
        st.error("Informe um telefone válido com DDD.")
    elif not confirma:
        st.error("Marque a confirmação de revisão dos dados.")
    else:
        ir_para(2)


def etapa_verificacao() -> None:
    passos(2)
    email = st.session_state.dados["EMAIL"].lower()
    if st.session_state.get("email_verificado") == email:
        ir_para(3)

    info = st.session_state.get("cod_cadastro")
    if not info or info["email"] != email:
        try:
            emitir_codigo(
                "cod_cadastro", email,
                "Marpe Star - Confirme seu e-mail",
                "Confirme seu e-mail",
                "Use o código abaixo para confirmar o e-mail do seu cadastro no clube Marpe Star.",
            )
        except ErroEmail as e:
            st.error(str(e))
            if st.button("Voltar e corrigir e-mail", key="ver_voltar_erro"):
                ir_para(1)
            return

    st.info(f"Enviamos um código de 6 dígitos para **{email}**. Confira também a caixa de spam.")
    with st.form("form_verificacao"):
        codigo = st.text_input("Código de verificação", max_chars=6, key="ver_codigo", placeholder="000000")
        b1, b2 = st.columns(2)
        voltar = b1.form_submit_button("Alterar e-mail", use_container_width=True)
        confirmar = b2.form_submit_button("Confirmar", type="primary", use_container_width=True)
    if st.button("Reenviar código", key="ver_reenviar"):
        try:
            emitir_codigo(
                "cod_cadastro", email,
                "Marpe Star - Confirme seu e-mail",
                "Confirme seu e-mail",
                "Use o código abaixo para confirmar o e-mail do seu cadastro no clube Marpe Star.",
            )
            st.success("Novo código enviado.")
        except ErroEmail as e:
            st.warning(str(e))

    if voltar:
        ir_para(1)
    if confirmar:
        erro = conferir_codigo("cod_cadastro", codigo)
        if erro:
            st.error(erro)
        else:
            st.session_state.email_verificado = email
            ir_para(3)


def etapa_senha() -> None:
    passos(3)
    if st.session_state.get("email_verificado") != st.session_state.dados["EMAIL"].lower():
        ir_para(2)
    st.caption("A senha deve ter no mínimo 8 caracteres, com pelo menos um número e uma letra maiúscula.")
    with st.form("form_senha"):
        senha = st.text_input("Crie sua senha", type="password", key="cad_senha")
        senha2 = st.text_input("Confirme a senha", type="password", key="cad_senha2")
        aceite = st.checkbox(key="cad_aceite", label="Aceito participar do clube Marpe Star e o uso dos meus dados para este fim.")
        b1, b2 = st.columns(2)
        voltar = b1.form_submit_button("Voltar", use_container_width=True)
        concluir = b2.form_submit_button("Finalizar cadastro", type="primary", use_container_width=True)

    if voltar:
        ir_para(1)
    if not concluir:
        return

    erros = validar_senha(senha)
    if erros:
        st.error("A senha precisa " + ", ".join(erros) + ".")
        return
    if senha != senha2:
        st.error("As senhas não conferem.")
        return
    if not aceite:
        st.error("É necessário aceitar os termos para participar.")
        return

    d = st.session_state.dados
    base = st.session_state.cliente_base
    registro = {
        "CODCLIENTE": base["CODCLIENTE"] if base else COD_NOVO_CLIENTE,
        "CNPJ": formatar_cnpj(st.session_state.cnpj),
        "NOME": d["NOME"].upper(),
        "FANTASIA": d["FANTASIA"].upper(),
        "CIDADE": d["CIDADE"].upper(),
        "BAIRRO": d["BAIRRO"].upper(),
        "ENDEREÇO": d["ENDERECO"].upper(),
        "TELEFONE": d["FONE1"],
        "EMAIL": d["EMAIL"].lower(),
        "SENHA": gerar_hash_senha(senha),
        "OBS": "" if base else "NOVO CADASTRO - CNPJ NÃO ENCONTRADO NA BASE",
    }
    try:
        salvar_cadastro(registro)
    except ValueError as e:
        st.error(str(e))
        return
    st.session_state.cadastro_final = registro
    ir_para(4)


def etapa_concluido() -> None:
    passos(4)
    r = st.session_state.cadastro_final
    st.balloons()
    st.success(f"Bem-vindo ao Marpe Star, **{r['FANTASIA'] or r['NOME']}**! Seu cadastro foi concluído.")
    st.write("Agora você já pode acumular estrelas nas suas compras e resgatar prêmios exclusivos.")
    b_login, b_novo = st.columns(2)
    entrar = b_login.button("Entrar agora", type="primary", use_container_width=True)
    novo = b_novo.button("Fazer novo cadastro", use_container_width=True)
    if entrar or novo:
        for k in ("cnpj", "cliente_base", "dados", "cadastro_final", "email_verificado", "cod_cadastro"):
            st.session_state.pop(k, None)
        if entrar:
            st.session_state.ms_modo = "login"
        ir_para(0)


def tela_cadastro() -> None:
    st.session_state.setdefault("etapa", 0)
    [etapa_cnpj, etapa_revisao, etapa_verificacao, etapa_senha, etapa_concluido][st.session_state.etapa]()


def _codigo_novo_email(email: str) -> None:
    emitir_codigo(
        "cod_novo_email", email,
        "Marpe Star - Confirme seu novo e-mail",
        "Confirme seu novo e-mail",
        "Use o código abaixo para confirmar a alteração do e-mail do seu cadastro no clube Marpe Star.",
    )


def _salvar_meus_dados(cnpj_dig: str, campos: dict) -> None:
    try:
        st.session_state.logado = atualizar_cadastro(cnpj_dig, campos)
    except ValueError as e:
        st.error(str(e))
        return
    for k in ("ms_dados_pendentes", "cod_novo_email", "med_senha_atual", "med_senha_nova", "med_senha_nova2"):
        st.session_state.pop(k, None)
    st.session_state.ms_dados_ok = True
    st.rerun()


def _confirmar_novo_email(cnpj_dig: str) -> None:
    pend = st.session_state.ms_dados_pendentes
    st.info(f"Para alterar o e-mail, enviamos um código para **{pend['EMAIL']}**. "
            "Confira também a caixa de spam.")
    with st.form("form_novo_email"):
        codigo = st.text_input("Código de verificação", max_chars=6, key="med_codigo", placeholder="000000")
        confirmar = st.form_submit_button("Confirmar e salvar", type="primary", use_container_width=True)
    c1, c2 = st.columns(2)
    if c1.button("Reenviar código", key="med_reenviar", use_container_width=True):
        try:
            _codigo_novo_email(pend["EMAIL"])
            st.success("Novo código enviado.")
        except ErroEmail as e:
            st.warning(str(e))
    if c2.button("Cancelar alteração", key="med_cancelar", use_container_width=True):
        for k in ("ms_dados_pendentes", "cod_novo_email"):
            st.session_state.pop(k, None)
        st.rerun()
    if confirmar:
        erro = conferir_codigo("cod_novo_email", codigo)
        if erro:
            st.error(erro)
        else:
            _salvar_meus_dados(cnpj_dig, pend)


def tela_meus_dados() -> None:
    """Edição do cadastro do cliente logado (o CNPJ não pode ser alterado)."""
    c = st.session_state.logado
    cnpj_dig = so_digitos(c["CNPJ"])
    if st.session_state.pop("ms_dados_ok", False):
        st.success("Dados atualizados com sucesso!")
    if st.session_state.get("ms_dados_pendentes"):
        _confirmar_novo_email(cnpj_dig)
        return

    with st.form("form_meus_dados"):
        st.text_input("CNPJ (não pode ser alterado)", value=formatar_cnpj(cnpj_dig), disabled=True,
                      key="med_cnpj")
        c1, c2 = st.columns(2)
        nome = c1.text_input("Razão social *", value=c.get("NOME", ""), key="med_nome")
        fantasia = c2.text_input("Nome fantasia *", value=c.get("FANTASIA", ""), key="med_fantasia")
        c3, c4 = st.columns(2)
        cidade = c3.text_input("Cidade *", value=c.get("CIDADE", ""), key="med_cidade")
        bairro = c4.text_input("Bairro *", value=c.get("BAIRRO", ""), key="med_bairro")
        endereco = st.text_input("Endereço *", value=c.get("ENDEREÇO", ""), key="med_endereco")
        c5, c6 = st.columns(2)
        fone = c5.text_input("Telefone *", value=c.get("TELEFONE", ""), key="med_fone",
                             placeholder="(49) 99999-9999")
        email = c6.text_input("E-mail *", value=c.get("EMAIL", ""), key="med_email",
                              placeholder="contato@empresa.com.br")
        st.markdown("**Alterar senha** (opcional: deixe em branco para manter a atual)")
        s1, s2, s3 = st.columns(3)
        senha_atual = s1.text_input("Senha atual", type="password", key="med_senha_atual")
        nova = s2.text_input("Nova senha", type="password", key="med_senha_nova")
        nova2 = s3.text_input("Confirme a nova senha", type="password", key="med_senha_nova2")
        salvar = st.form_submit_button("Salvar alterações", type="primary", use_container_width=True)
    if not salvar:
        return

    novos = {
        "NOME": nome.strip().upper(), "FANTASIA": fantasia.strip().upper(), "CIDADE": cidade.strip().upper(),
        "BAIRRO": bairro.strip().upper(), "ENDEREÇO": endereco.strip().upper(), "TELEFONE": fone.strip(),
        "EMAIL": email.strip().lower(),
    }
    if any(not v for v in novos.values()):
        st.error("Preencha todos os campos obrigatórios (*).")
        return
    if not email_valido(novos["EMAIL"]):
        st.error("Informe um e-mail válido.")
        return
    if len(so_digitos(novos["TELEFONE"])) < 10:
        st.error("Informe um telefone válido com DDD.")
        return
    if senha_atual or nova or nova2:
        if not conferir_senha(senha_atual, c.get("SENHA", "")):
            st.error("Senha atual incorreta.")
            return
        erros = validar_senha(nova)
        if erros:
            st.error("A nova senha precisa " + ", ".join(erros) + ".")
            return
        if nova != nova2:
            st.error("As novas senhas não conferem.")
            return
        novos["SENHA"] = gerar_hash_senha(nova)

    if novos["EMAIL"] != limpar(c.get("EMAIL")).lower():
        # O e-mail é usado na recuperação de senha: só troca depois de confirmar o novo endereço.
        try:
            _codigo_novo_email(novos["EMAIL"])
        except ErroEmail as e:
            st.error(str(e))
            return
        st.session_state.ms_dados_pendentes = novos
        st.rerun()
    _salvar_meus_dados(cnpj_dig, novos)


def sair() -> None:
    for k in ("logado", "ms_editar_dados", "ms_dados_pendentes", "cod_novo_email"):
        st.session_state.pop(k, None)
    st.rerun()


def tela_login() -> None:
    # Os ícones à esquerda dos campos vêm do estilo.css (.st-key-login_cnpj / .st-key-login_senha).
    with st.form("form_login", border=False):
        cnpj = st.text_input("CNPJ", placeholder="CNPJ da empresa", max_chars=18, key="login_cnpj",
                             label_visibility="collapsed")
        senha = st.text_input("Senha", type="password", placeholder="Senha", key="login_senha",
                              label_visibility="collapsed")
        entrar = st.form_submit_button("Entrar", type="primary", use_container_width=True)
    if entrar:
        cad = buscar_cadastro(so_digitos(cnpj))
        if cad and conferir_senha(senha, cad["SENHA"]):
            st.session_state.logado = cad
            st.rerun()
        st.error("CNPJ ou senha incorretos.")

    rec_ativo = "rec_cnpj" in st.session_state or "rec_sucesso" in st.session_state
    with st.expander("Esqueci minha senha", expanded=rec_ativo):
        tela_recuperar_senha()


def _enviar_codigo_recuperacao(email: str) -> None:
    emitir_codigo(
        "cod_recuperacao", email,
        "Marpe Star - Redefinição de senha",
        "Redefinição de senha",
        "Recebemos uma solicitação para redefinir a senha do seu acesso ao clube Marpe Star. "
        "Use o código abaixo para criar uma nova senha.",
    )


def tela_recuperar_senha() -> None:
    if st.session_state.pop("rec_sucesso", False):
        st.success("Senha redefinida com sucesso! Faça login com a nova senha.")

    if "rec_cnpj" not in st.session_state:
        with st.form("form_rec_cnpj"):
            cnpj = st.text_input("CNPJ cadastrado", placeholder="00.000.000/0000-00", max_chars=18, key="rec_cnpj_in")
            enviar = st.form_submit_button("Enviar código por e-mail", type="primary", use_container_width=True)
        if enviar:
            cad = buscar_cadastro(so_digitos(cnpj))
            if not cad:
                st.error("CNPJ não encontrado no Marpe Star. Faça seu cadastro em **Cadastrar minha empresa**.")
                return
            try:
                _enviar_codigo_recuperacao(cad["EMAIL"])
            except ErroEmail as e:
                st.error(str(e))
                return
            st.session_state.rec_cnpj = so_digitos(cnpj)
            st.session_state.rec_email = cad["EMAIL"]
            st.rerun()
        return

    st.info(f"Enviamos um código para **{mascarar_email(st.session_state.rec_email)}**. "
            "Confira também a caixa de spam.")
    st.caption("A nova senha deve ter no mínimo 8 caracteres, com pelo menos um número e uma letra maiúscula.")
    with st.form("form_rec_senha"):
        codigo = st.text_input("Código recebido", max_chars=6, key="rec_codigo", placeholder="000000")
        nova = st.text_input("Nova senha", type="password", key="rec_nova")
        nova2 = st.text_input("Confirme a nova senha", type="password", key="rec_nova2")
        redefinir = st.form_submit_button("Redefinir senha", type="primary", use_container_width=True)
    c1, c2 = st.columns(2)
    reenviar = c1.button("Reenviar código", key="rec_reenviar", use_container_width=True)
    cancelar = c2.button("Cancelar", key="rec_cancelar", use_container_width=True)

    if cancelar:
        for k in ("rec_cnpj", "rec_email", "cod_recuperacao"):
            st.session_state.pop(k, None)
        st.rerun()
    if reenviar:
        try:
            _enviar_codigo_recuperacao(st.session_state.rec_email)
            st.success("Novo código enviado.")
        except ErroEmail as e:
            st.warning(str(e))
    if not redefinir:
        return

    erros = validar_senha(nova)
    if erros:
        st.error("A senha precisa " + ", ".join(erros) + ".")
        return
    if nova != nova2:
        st.error("As senhas não conferem.")
        return
    erro = conferir_codigo("cod_recuperacao", codigo)
    if erro:
        st.error(erro)
        return
    atualizar_senha(st.session_state.rec_cnpj, gerar_hash_senha(nova))
    for k in ("rec_cnpj", "rec_email"):
        st.session_state.pop(k, None)
    st.session_state.rec_sucesso = True
    st.rerun()


# ---------------------------------------------------------------- campanhas
MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
NOME_NIVEL_CURTO = {cp.MENSAL: "", cp.TRIMESTRE: "Trimestre", cp.PERIODO: "Período"}
SITUACAO_UNIDADE = {
    "cumprida": ("✔", "Cumprida"), "andamento": ("⏳", "Em andamento"),
    "perdida": ("✖", "Não atingida"), "futura": ("•", "A iniciar"),
}


def _mtime(caminho: Path) -> float:
    return caminho.stat().st_mtime if caminho.exists() else 0.0


@st.cache_data(show_spinner=False)
def carregar_campanhas(_mtime_arquivo: float) -> list[cp.Campanha]:
    return cp.ler_campanhas(CAMPANHAS_CSV)


@st.cache_data(show_spinner=False)
def carregar_produtos(_mtime_arquivo: float) -> dict[str, dict[str, str]]:
    return cp.ler_produtos(PRODUTOS) if PRODUTOS.exists() else {}


@st.cache_data(show_spinner="Carregando suas compras...", max_entries=24)
def carregar_pedidos(arquivo: str, _mtime_arquivo: float) -> pd.DataFrame:
    return cp.ler_pedidos(Path(arquivo))


def compras_do_cliente(codcliente: str, lista: list[cp.Campanha]) -> pd.DataFrame:
    if not lista:
        return pd.DataFrame(columns=["CODCLIENTE", "DATA", "CODPRODUTO", "QTDE", "VALOR"])
    inicio, final = min(c.inicio for c in lista), max(c.final for c in lista)
    partes = []
    for arq in cp.arquivos_pedidos(PASTA_BASES, inicio, final):
        df = carregar_pedidos(str(arq), _mtime(arq))
        partes.append(df[df["CODCLIENTE"] == codcliente])
    if not partes:
        return pd.DataFrame(columns=["CODCLIENTE", "DATA", "CODPRODUTO", "QTDE", "VALOR"])
    return pd.concat(partes, ignore_index=True)


def _dt(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def _rotulo_janela(nivel: int, ini: date, fim: date) -> str:
    if nivel == cp.MENSAL:
        return f"{MESES[ini.month - 1]}/{ini.year}"
    return f"{ini:%d/%m} a {fim:%d/%m/%Y}"


def _num_br(v: float, casas: int = 0) -> str:
    return f"{v:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _regra_campanha(c: cp.Campanha) -> str:
    exige = []
    if c.qtde_min > 0:
        exige.append(f"mín. {_num_br(c.qtde_min)} un.")
    if c.valor_min > 0:
        exige.append(f"mín. R$ {_num_br(c.valor_min, 2)}")
    contagem, exigencia = max(c.niveis), min(c.niveis)
    por = {cp.MENSAL: "por mês", cp.TRIMESTRE: "por trimestre", cp.PERIODO: "no período"}
    if contagem == exigencia:
        quando = por[contagem]
    else:
        cada = {cp.MENSAL: "em cada mês", cp.TRIMESTRE: "em cada trimestre"}[exigencia]
        quando = f"{cada} {'do trimestre' if contagem == cp.TRIMESTRE else 'do período'}"
    vezes = "acumula a cada vez" if c.multiplos and contagem != cp.PERIODO else "conta uma vez"
    estrelas = f"{c.vale} estrela{'s' if c.vale != 1 else ''}"
    return f"{' e '.join(exige) or 'compra'} {quando} · {estrelas} ({vezes})"


PARTICIPANTES_ABERTO_ATE = 8


def _html_participantes(c: cp.Campanha, catalogo: dict[str, dict[str, str]],
                        compradas: dict[str, float] | None = None) -> str:
    """Lista recolhível dos produtos participantes; `compradas` destaca o que o cliente já comprou."""
    grupos = cp.produtos_participantes(c, catalogo)
    if not grupos:
        return ('<div class="ms-part"><div class="ms-part-tit">Produtos participantes</div>'
                '<span class="ms-prod">Todos os produtos (valor do pedido)</span></div>')
    total = sum(len(g.produtos) for g in grupos)
    corpo = ""
    for g in grupos:
        itens = ""
        for cod, nome in g.produtos:
            qtde = (compradas or {}).get(cod, 0)
            extra = f' <b>✔ {_num_br(qtde)} un.</b>' if qtde else ""
            itens += f'<span class="ms-prod {"ok" if qtde else ""}">{cod} · {html.escape(nome)}{extra}</span>'
        corpo += f'<div class="ms-part-grupo">{html.escape(g.titulo)}</div><div class="ms-prods">{itens}</div>'
    aberto = " open" if total <= PARTICIPANTES_ABERTO_ATE else ""
    return (f'<details class="ms-part"{aberto}><summary>Produtos participantes ({total})</summary>'
            f'{corpo}</details>')


def painel_campanhas(lista: list[cp.Campanha], hoje: date) -> None:
    ativas = [c for c in lista if c.status(hoje) == "ativa"]
    encerradas = [c for c in lista if c.status(hoje) == "encerrada"]
    futuras = [c for c in lista if c.status(hoje) == "futura"]
    catalogo = carregar_produtos(_mtime(PRODUTOS))

    def cartao(c: cp.Campanha, classe: str) -> str:
        participantes = _html_participantes(c, catalogo) if classe != "encerrada" else ""
        return (f'<div class="ms-camp {classe}"><div class="ms-camp-nome">{html.escape(c.nome)}</div>'
                f'<div class="ms-camp-per">{_dt(c.inicio)} a {_dt(c.final)}</div>'
                f'<div class="ms-camp-mec">{html.escape(c.mecanica)}</div>'
                f'<div class="ms-camp-regra">{html.escape(_regra_campanha(c))}</div>{participantes}</div>')

    def secao(titulo: str, itens: list[cp.Campanha], classe: str) -> str:
        return (f'<p class="ms-secao">{titulo}</p><div class="ms-camp-grade">'
                + "".join(cartao(c, classe) for c in itens) + "</div>")

    # A lista só aparece depois de clicar em um dos contadores; clicar de novo recolhe.
    filtro = st.session_state.get("ms_camp_filtro")
    with st.container(key="ms_painel_campanhas"):
        st.markdown('<p class="ms-titulo">Campanhas</p>', unsafe_allow_html=True)
        with st.container(key="ms_contadores"):
            b_ativas, b_encerradas = st.columns(2)
            botoes = (
                (b_ativas, "ativa", f"**{len(ativas)}** em vigência"),
                (b_encerradas, "encerrada",
                 f"**{len(encerradas)}** encerrada{'s' if len(encerradas) != 1 else ''}"),
            )
            for coluna, valor, rotulo in botoes:
                if coluna.button(rotulo, key=f"ms_btn_{valor}", use_container_width=True,
                                 type="primary" if filtro == valor else "secondary"):
                    st.session_state.ms_camp_filtro = None if filtro == valor else valor
                    st.rerun()

        corpo = ""
        if filtro == "ativa":
            if ativas:
                corpo += secao("Em vigência", ativas, "ativa")
            if futuras:
                corpo += secao("Em breve", futuras, "futura")
            if not ativas and not futuras:
                corpo += '<p class="ms-sub">Nenhuma campanha em vigência no momento.</p>'
        elif filtro == "encerrada":
            corpo += (secao("Encerradas", encerradas, "encerrada") if encerradas
                      else '<p class="ms-sub">Nenhuma campanha encerrada.</p>')
        if corpo:
            st.markdown(corpo, unsafe_allow_html=True)


def painel_pontuacao(cliente: dict, lista: list[cp.Campanha], hoje: date) -> None:
    visiveis = [c for c in lista if c.status(hoje) != "futura"]
    compras = compras_do_cliente(limpar(cliente.get("CODCLIENTE")), visiveis)
    catalogo = carregar_produtos(_mtime(PRODUTOS))
    familias = {cod: p["familia"] for cod, p in catalogo.items()}
    resultados = [cp.apurar(c, compras, familias, hoje) for c in visiveis]
    grupos = {
        "ano": [r for r in resultados if r.campanha.inicio.year <= hoje.year <= r.campanha.final.year],
        "ativa": [r for r in resultados if r.campanha.status(hoje) == "ativa"],
        "encerrada": [r for r in resultados if r.campanha.status(hoje) == "encerrada"],
    }
    rotulos = {"ano": f"no ano de {hoje.year}", "ativa": "em campanhas ativas",
               "encerrada": "em campanhas encerradas"}
    total_ano = sum(r.estrelas for r in grupos["ano"])
    total_ativas = sum(r.estrelas for r in grupos["ativa"])

    # As campanhas só aparecem depois de clicar em um dos totais; clicar de novo recolhe.
    filtro = st.session_state.get("ms_pont_filtro")
    with st.container(key="ms_painel_pontuacao"):
        st.markdown(
            '<p class="ms-pont-titulo">Minha Pontuação</p>'
            f'<p class="ms-pont-total">{_num_br(total_ano)} Estrela{"s" if total_ano != 1 else ""}'
            f' <span>★</span></p>'
            f'<p class="ms-pont-ativas"><b>{_num_br(total_ativas)}</b> estrela{"s" if total_ativas != 1 else ""}'
            f' em campanhas ativas · {hoje.year}</p>'
            '<p class="ms-pont-dica">Toque em um dos totais para ver o detalhe por campanha</p>',
            unsafe_allow_html=True,
        )
        with st.container(key="ms_pont_totais"):
            for coluna, (valor, itens) in zip(st.columns(3), grupos.items()):
                total = sum(r.estrelas for r in itens)
                rotulo = f"**⭐ {_num_br(total)}** {rotulos[valor]}"
                if coluna.button(rotulo, key=f"ms_pbtn_{valor}", use_container_width=True,
                                 type="primary" if filtro == valor else "secondary"):
                    st.session_state.ms_pont_filtro = None if filtro == valor else valor
                    st.rerun()
        if filtro in grupos:
            corpo = _html_pontuacao(grupos[filtro], compras, familias, catalogo, hoje)
            st.markdown(corpo or '<p class="ms-sub">Nenhuma campanha para mostrar.</p>',
                        unsafe_allow_html=True)


def _html_pontuacao(resultados: list[cp.Resultado], compras: pd.DataFrame, familias: dict[str, str],
                    catalogo: dict[str, dict[str, str]], hoje: date) -> str:
    corpo = ""
    for r in resultados:
        c = r.campanha
        contagem, exigencia = max(c.niveis), min(c.niveis)
        pct = 0 if not r.estrelas_max else round(100 * r.estrelas / r.estrelas_max)
        unidades = ""
        for u in r.unidades:
            icone, texto = SITUACAO_UNIDADE[u.situacao]
            etapas = ""
            for e in u.etapas:
                partes = []
                if c.qtde_min > 0 or c.valor_min <= 0:
                    meta = f" / {_num_br(c.qtde_min)}" if c.qtde_min > 0 else ""
                    partes.append(f"{_num_br(e.qtde)}{meta} un.")
                if c.valor_min > 0:
                    partes.append(f"R$ {_num_br(e.valor, 2)} / {_num_br(c.valor_min, 2)}")
                etapas += (f'<span class="ms-etapa {"ok" if e.cumprida else ""}">'
                           f'{_rotulo_janela(exigencia, e.inicio, e.final)}: {" · ".join(partes)}</span>')
            rotulo = f"{NOME_NIVEL_CURTO[contagem]} {_rotulo_janela(contagem, u.inicio, u.final)}".strip()
            unidades += (f'<div class="ms-unid {u.situacao}"><div class="ms-unid-cab">{icone} {rotulo}'
                         f' <em>{texto}</em></div><div class="ms-etapas">{etapas}</div></div>')
        compradas = cp.itens_da_campanha(c, compras, familias).groupby("CODPRODUTO")["QTDE"].sum().to_dict()
        corpo += (
            f'<div class="ms-pont {c.status(hoje)}">'
            f'<div class="ms-pont-cab"><span class="ms-camp-nome">{html.escape(c.nome)}</span>'
            f'<span class="ms-pont-est">⭐ {r.estrelas} / {r.estrelas_max}</span></div>'
            f'<div class="ms-camp-mec">{html.escape(c.mecanica)}</div>'
            f'<div class="ms-barra"><div style="width:{pct}%"></div></div>'
            f'<div class="ms-unids">{unidades}</div>{_html_participantes(c, catalogo, compradas)}</div>'
        )
    return corpo


# ---------------------------------------------------------------- área administrativa (?admin)
ADMIN_MAX_TENTATIVAS = 5
ADMIN_BLOQUEIO_SEG = 5 * 60
ADMIN_EMAIL_PADRAO = "ti@grupomarpe.com.br"
# Senha redefinida pela tela "Redefinir senha"; quando existe, vale no lugar de [admin] senha_hash.
ADMIN_SENHA_ARQ = BASE_DIR / ".streamlit" / "admin_senha.hash"
NOME_STATUS = {"ativa": "Em vigência", "encerrada": "Encerrada", "futura": "Em breve"}
CLIENTE_COLUNAS = ["CODCLIENTE", "CNPJ", "NOME", "FANTASIA", "CIDADE", "TELEFONE", "EMAIL"]
APURACAO_COLUNAS = (["CODPROMO", "CAMPANHA", "SITUACAO", "INICIO", "FINAL"] + CLIENTE_COLUNAS
                    + ["PERIODOS_CUMPRIDOS", "PERIODOS_TOTAL", "ESTRELAS", "ESTRELAS_MAX", "OBS"])
APURACAO_NUMERICAS = ["PERIODOS_CUMPRIDOS", "PERIODOS_TOTAL", "ESTRELAS", "ESTRELAS_MAX"]


def _chave_dados(lista: list[cp.Campanha]) -> tuple:
    """Muda sempre que algum arquivo usado na apuração muda (invalida o cache)."""
    arqs = cp.arquivos_pedidos(PASTA_BASES, min(c.inicio for c in lista), max(c.final for c in lista)) if lista else []
    return (_mtime(CAMPANHAS_CSV), _mtime(CADASTRO_CLIENTE), _mtime(PRODUTOS),
            tuple((str(a), _mtime(a)) for a in arqs))


@st.cache_data(show_spinner="Calculando a pontuação de todos os clientes...", max_entries=4)
def apurar_todos(chave: tuple, hoje: date) -> pd.DataFrame:
    """Uma linha por cliente cadastrado x campanha (em vigência ou encerrada), com o mesmo
    cálculo da tela "Minha pontuação"."""
    lista = [c for c in carregar_campanhas(_mtime(CAMPANHAS_CSV)) if c.status(hoje) != "futura"]
    clientes = ler_cadastros()
    if not lista or clientes.empty:
        return pd.DataFrame(columns=APURACAO_COLUNAS)
    familias = {cod: p["familia"] for cod, p in carregar_produtos(_mtime(PRODUTOS)).items()}

    codigos = set(clientes["CODCLIENTE"].map(limpar)) - {"", COD_NOVO_CLIENTE}
    partes = []
    for arq in cp.arquivos_pedidos(PASTA_BASES, min(c.inicio for c in lista), max(c.final for c in lista)):
        df = carregar_pedidos(str(arq), _mtime(arq))
        partes.append(df[df["CODCLIENTE"].isin(codigos)])
    compras = (pd.concat(partes, ignore_index=True) if partes
               else pd.DataFrame(columns=["CODCLIENTE", "DATA", "CODPRODUTO", "QTDE", "VALOR"]))
    por_cliente = dict(tuple(compras.groupby("CODCLIENTE")))
    vazio = compras.iloc[0:0]

    linhas = []
    for cli in clientes.to_dict("records"):
        cod = limpar(cli["CODCLIENTE"])
        # Clientes novos recebem o código genérico do ERP: não dá para atribuir compras a eles.
        sem_codigo = cod in ("", COD_NOVO_CLIENTE)
        dados = {col: limpar(cli.get(col)) for col in CLIENTE_COLUNAS}
        for c in lista:
            r = cp.apurar(c, vazio if sem_codigo else por_cliente.get(cod, vazio), familias, hoje)
            linhas.append({
                "CODPROMO": c.codigo, "CAMPANHA": c.nome, "SITUACAO": NOME_STATUS[c.status(hoje)],
                "INICIO": _dt(c.inicio), "FINAL": _dt(c.final), **dados,
                "PERIODOS_CUMPRIDOS": sum(u.cumprida for u in r.unidades),
                "PERIODOS_TOTAL": len(r.unidades),
                "ESTRELAS": r.estrelas, "ESTRELAS_MAX": r.estrelas_max,
                "OBS": "Cliente sem código no ERP (não pontua)" if sem_codigo else "",
            })
    return pd.DataFrame(linhas, columns=APURACAO_COLUNAS)


def arquivo_fechamento(codigo: str) -> Path | None:
    if not APURACOES_DIR.exists():
        return None
    return next(iter(sorted(APURACOES_DIR.glob(f"{codigo}_*.csv"))), None)


def ler_fechamento(arq: Path) -> pd.DataFrame:
    df = pd.read_csv(arq, sep=";", encoding="utf-8-sig", dtype=str).fillna("")
    for col in APURACAO_NUMERICAS:
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0).astype(int)
    return df


def fechar_apuracao(c: cp.Campanha, linhas: pd.DataFrame, usuario: str) -> Path:
    """Grava o resultado oficial da campanha encerrada; a partir daí o relatório usa este arquivo."""
    APURACOES_DIR.mkdir(parents=True, exist_ok=True)
    antigo = arquivo_fechamento(c.codigo)
    slug = re.sub(r"[^A-Za-z0-9]+", "_", c.nome).strip("_").upper()[:40] or "CAMPANHA"
    destino = APURACOES_DIR / f"{c.codigo}_{slug}.csv"
    saida = linhas[APURACAO_COLUNAS].assign(
        FECHADO_EM=datetime.now().strftime("%d/%m/%Y %H:%M"), FECHADO_POR=usuario)
    temp = destino.with_suffix(".tmp")
    saida.to_csv(temp, sep=";", encoding="utf-8-sig", index=False)
    if antigo and antigo != destino:
        antigo.unlink()
    temp.replace(destino)
    return destino


def relatorio_com_fechamentos(ao_vivo: pd.DataFrame, lista: list[cp.Campanha]) -> pd.DataFrame:
    """Campanhas fechadas usam o resultado gravado; as demais, o cálculo ao vivo."""
    partes = []
    for c in lista:
        arq = arquivo_fechamento(c.codigo)
        if arq:
            df = ler_fechamento(arq)
            df["FONTE"] = f"Fechamento oficial ({df['FECHADO_EM'].iloc[0] if len(df) else '-'})"
        else:
            df = ao_vivo[ao_vivo["CODPROMO"] == c.codigo].copy()
            df["FONTE"] = "Calculado agora"
        partes.append(df[APURACAO_COLUNAS + ["FONTE"]])
    if not partes:
        return pd.DataFrame(columns=APURACAO_COLUNAS + ["FONTE"])
    return pd.concat(partes, ignore_index=True)


def resumo_por_cliente(rel: pd.DataFrame) -> pd.DataFrame:
    chave = ["CODCLIENTE", "CNPJ", "NOME", "FANTASIA", "CIDADE"]
    if rel.empty:
        return pd.DataFrame(columns=chave + ["TOTAL"])
    tab = rel.pivot_table(index=chave, columns="CAMPANHA", values="ESTRELAS", aggfunc="sum", fill_value=0)
    tab["TOTAL"] = tab.sum(axis=1)
    tab.columns.name = None
    return tab.reset_index().sort_values(["TOTAL", "NOME"], ascending=[False, True])


def gerar_premios(rel_campanha: pd.DataFrame, estrelas_por_premio: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Prêmios por cliente (estrelas // N) e a lista de cupons numerados para sorteio."""
    base = rel_campanha[rel_campanha["ESTRELAS"] > 0].sort_values("NOME")
    premios = base[CLIENTE_COLUNAS + ["ESTRELAS"]].assign(
        QUANTIDADE=base["ESTRELAS"] // estrelas_por_premio)
    premios = premios[premios["QUANTIDADE"] > 0]
    cupons = [{"CUPOM": 0, **{col: r[col] for col in CLIENTE_COLUNAS}}
              for r in premios.to_dict("records") for _ in range(int(r["QUANTIDADE"]))]
    for n, cupom in enumerate(cupons, start=1):
        cupom["CUPOM"] = n
    return premios.reset_index(drop=True), pd.DataFrame(cupons, columns=["CUPOM"] + CLIENTE_COLUNAS)


def _excel(abas: dict[str, pd.DataFrame]) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        for nome, df in abas.items():
            df.to_excel(w, sheet_name=nome[:31], index=False)
    return buf.getvalue()


def _admin_config() -> tuple[str, str, str]:
    """(usuário, hash da senha, e-mail para redefinição) do administrador."""
    cfg = _secrets_secao("admin")
    hash_ = ADMIN_SENHA_ARQ.read_text(encoding="utf-8").strip() if ADMIN_SENHA_ARQ.exists() else ""
    return (limpar(cfg.get("usuario")), hash_ or limpar(cfg.get("senha_hash")),
            limpar(cfg.get("email")) or ADMIN_EMAIL_PADRAO)


def _enviar_codigo_admin(email: str) -> None:
    emitir_codigo(
        "cod_admin", email,
        "Marpe Star - Redefinição de senha do acesso interno",
        "Redefinição de senha do acesso interno",
        "Foi solicitada a redefinição da senha da área administrativa (apuração) do Marpe Star. "
        "Use o código abaixo para criar uma nova senha.",
    )


def tela_admin_redefinir(email: str) -> None:
    if st.session_state.pop("adm_rec_sucesso", False):
        st.success("Senha redefinida com sucesso! Entre com a nova senha.")
    if not st.session_state.get("adm_rec"):
        st.caption(f"Um código de verificação será enviado para **{mascarar_email(email)}**.")
        if st.button("Enviar código de redefinição", key="adm_rec_enviar", use_container_width=True):
            try:
                _enviar_codigo_admin(email)
            except ErroEmail as e:
                st.error(str(e))
                return
            log.warning("Código de redefinição da senha de administrador enviado para %s", email)
            st.session_state.adm_rec = True
            st.rerun()
        return

    st.info(f"Enviamos um código para **{mascarar_email(email)}**. Confira também a caixa de spam.")
    st.caption("A nova senha deve ter no mínimo 8 caracteres, com pelo menos um número e uma letra maiúscula.")
    with st.form("form_adm_rec"):
        codigo = st.text_input("Código recebido", max_chars=6, key="adm_rec_codigo", placeholder="000000")
        nova = st.text_input("Nova senha", type="password", key="adm_rec_nova")
        nova2 = st.text_input("Confirme a nova senha", type="password", key="adm_rec_nova2")
        redefinir = st.form_submit_button("Redefinir senha", type="primary", use_container_width=True)
    c1, c2 = st.columns(2)
    if c1.button("Reenviar código", key="adm_rec_reenviar", use_container_width=True):
        try:
            _enviar_codigo_admin(email)
            st.success("Novo código enviado.")
        except ErroEmail as e:
            st.warning(str(e))
    if c2.button("Cancelar", key="adm_rec_cancelar", use_container_width=True):
        st.session_state.pop("adm_rec", None)
        st.session_state.pop("cod_admin", None)
        st.rerun()
    if not redefinir:
        return

    erros = validar_senha(nova)
    if erros:
        st.error("A senha precisa " + ", ".join(erros) + ".")
        return
    if nova != nova2:
        st.error("As senhas não conferem.")
        return
    erro = conferir_codigo("cod_admin", codigo)
    if erro:
        st.error(erro)
        return
    ADMIN_SENHA_ARQ.parent.mkdir(parents=True, exist_ok=True)
    ADMIN_SENHA_ARQ.write_text(gerar_hash_senha(nova), encoding="utf-8")
    log.warning("Senha de administrador redefinida por código enviado a %s", email)
    for k in ("adm_rec", "adm_bloqueio", "adm_tentativas"):
        st.session_state.pop(k, None)
    st.session_state.adm_rec_sucesso = True
    st.rerun()


def tela_admin_login() -> None:
    usuario_cfg, hash_cfg, email = _admin_config()
    if not usuario_cfg:
        st.error("Área administrativa não configurada. Defina `usuario` na seção `[admin]` "
                 "do `.streamlit/secrets.toml`.")
        return
    rec_ativo = st.session_state.get("adm_rec") or st.session_state.get("adm_rec_sucesso")
    restante = st.session_state.get("adm_bloqueio", 0) - time.time()
    if restante > 0:
        st.error(f"Muitas tentativas incorretas. Tente novamente em {int(restante // 60) + 1} min "
                 "ou redefina a senha abaixo.")
    elif not hash_cfg:
        st.warning("Nenhuma senha definida ainda. Use **Redefinir senha** abaixo para criar uma.")
    else:
        _form_admin_login(usuario_cfg, hash_cfg)
    with st.expander("🔑 Esqueci a senha / Redefinir senha", expanded=bool(rec_ativo or not hash_cfg)):
        tela_admin_redefinir(email)


def _form_admin_login(usuario_cfg: str, hash_cfg: str) -> None:
    with st.form("form_admin"):
        usuario = st.text_input("Usuário", key="adm_usuario")
        senha = st.text_input("Senha", type="password", key="adm_senha")
        entrar = st.form_submit_button("Entrar", type="primary", use_container_width=True)
    if not entrar:
        return
    usuario_ok = hmac.compare_digest(usuario.strip().lower().encode(), usuario_cfg.lower().encode())
    if conferir_senha(senha, hash_cfg) and usuario_ok:
        st.session_state.admin = usuario_cfg
        st.session_state.pop("adm_tentativas", None)
        st.rerun()
    time.sleep(1)
    tentativas = st.session_state.get("adm_tentativas", 0) + 1
    if tentativas >= ADMIN_MAX_TENTATIVAS:
        st.session_state.adm_bloqueio = time.time() + ADMIN_BLOQUEIO_SEG
        tentativas = 0
    st.session_state.adm_tentativas = tentativas
    log.warning("Falha de login na área administrativa (usuário informado: %r)", usuario)
    st.error("Usuário ou senha incorretos.")


def _aba_relatorio(rel: pd.DataFrame, hoje: date) -> None:
    f1, f2 = st.columns([1, 2])
    situacoes = f1.multiselect("Situação", ["Em vigência", "Encerrada"], default=["Em vigência", "Encerrada"],
                               key="adm_f_situacao")
    opcoes = rel.loc[rel["SITUACAO"].isin(situacoes), "CAMPANHA"].drop_duplicates().tolist()
    campanhas = f2.multiselect("Campanhas", opcoes, placeholder="Todas", key="adm_f_campanhas")
    f3, f4 = st.columns([2, 1])
    busca = f3.text_input("Buscar cliente (nome, fantasia, CNPJ ou código)", key="adm_f_busca")
    so_com_estrelas = f4.checkbox("Só clientes com estrelas", key="adm_f_estrelas")

    filtro = rel["SITUACAO"].isin(situacoes)
    if campanhas:
        filtro &= rel["CAMPANHA"].isin(campanhas)
    if busca.strip():
        termo = busca.strip().lower()
        alvo = (rel["NOME"] + " " + rel["FANTASIA"] + " " + rel["CNPJ"] + " "
                + rel["CNPJ"].map(so_digitos) + " " + rel["CODCLIENTE"]).str.lower()
        filtro &= alvo.str.contains(termo, regex=False)
    det = rel[filtro]
    resumo = resumo_por_cliente(det)
    if so_com_estrelas:
        det = det[det["ESTRELAS"] > 0]
        resumo = resumo[resumo["TOTAL"] > 0]

    st.download_button(
        "⬇ Baixar relatório (Excel)", type="primary",
        data=_excel({"Resumo por cliente": resumo, "Detalhado": det}),
        file_name=f"marpe_star_pontuacao_{hoje:%Y-%m-%d}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    st.markdown(f"**Resumo por cliente** · {len(resumo)} cliente(s)")
    st.dataframe(resumo, hide_index=True, use_container_width=True)
    st.markdown(f"**Detalhado por cliente e campanha** · {len(det)} linha(s)")
    st.dataframe(det, hide_index=True, use_container_width=True)


def _aba_fechamento(ao_vivo: pd.DataFrame, lista: list[cp.Campanha], hoje: date) -> None:
    pasta = APURACOES_DIR.relative_to(BASE_DIR) if APURACOES_DIR.is_relative_to(BASE_DIR) else APURACOES_DIR
    st.caption("Ao fechar a apuração de uma campanha encerrada, o resultado é gravado em "
               f"`{pasta}` e passa a ser o resultado oficial usado no "
               "relatório, mesmo que as vendas sejam alteradas depois.")
    encerradas = [c for c in lista if c.status(hoje) == "encerrada"]
    if not encerradas:
        st.info("Nenhuma campanha encerrada ainda.")
    for c in encerradas:
        arq = arquivo_fechamento(c.codigo)
        with st.container(border=True):
            info, acao = st.columns([3, 2])
            info.markdown(f"**{c.nome}** · {_dt(c.inicio)} a {_dt(c.final)}")
            if arq:
                fechado = ler_fechamento(arq)
                quando = fechado["FECHADO_EM"].iloc[0] if len(fechado) else "-"
                por = fechado["FECHADO_POR"].iloc[0] if len(fechado) else "-"
                info.markdown(f"✅ Fechada em **{quando}** por **{por}** · "
                              f"{int(fechado['ESTRELAS'].sum())} estrelas no total")
                acao.download_button("⬇ Baixar fechamento", data=arq.read_bytes(), file_name=arq.name,
                                     mime="text/csv", key=f"adm_baixar_{c.codigo}", use_container_width=True)
                confirmar = acao.checkbox("Refazer com os dados atuais", key=f"adm_conf_{c.codigo}")
                if confirmar and acao.button("Refazer fechamento", key=f"adm_refazer_{c.codigo}",
                                             use_container_width=True):
                    fechar_apuracao(c, ao_vivo[ao_vivo["CODPROMO"] == c.codigo], st.session_state.admin)
                    st.session_state.pop(f"adm_conf_{c.codigo}", None)
                    st.rerun()
            else:
                linhas = ao_vivo[ao_vivo["CODPROMO"] == c.codigo]
                info.markdown(f"⏳ Apuração pendente · {int(linhas['ESTRELAS'].sum())} estrelas calculadas agora")
                if acao.button("Fechar apuração", type="primary", key=f"adm_fechar_{c.codigo}",
                               use_container_width=True):
                    fechar_apuracao(c, linhas, st.session_state.admin)
                    st.rerun()


def _aba_premios(rel: pd.DataFrame, lista: list[cp.Campanha], hoje: date) -> None:
    if not lista:
        st.info("Nenhuma campanha disponível.")
        return
    nomes = {f"{c.nome} ({NOME_STATUS[c.status(hoje)].lower()})": c for c in lista}
    c1, c2 = st.columns([2, 1])
    c = nomes[c1.selectbox("Campanha", list(nomes), key="adm_p_campanha")]
    por = c2.number_input("Estrelas por prêmio/cupom", min_value=1, value=1, step=1, key="adm_p_por")
    st.caption(f"Mecânica: {c.mecanica or '-'}")
    if c.status(hoje) == "ativa":
        st.warning("Campanha ainda em vigência: os números abaixo são parciais.")
    elif not arquivo_fechamento(c.codigo):
        st.warning("Apuração ainda não fechada: os números abaixo são calculados agora. "
                   "Feche a apuração na aba **Fechamento** para congelar o resultado oficial.")
    premios, cupons = gerar_premios(rel[rel["CODPROMO"] == c.codigo], int(por))
    m1, m2 = st.columns(2)
    m1.metric("Clientes premiados", len(premios))
    m2.metric("Prêmios / cupons", len(cupons))
    slug = re.sub(r"[^A-Za-z0-9]+", "_", c.nome).strip("_").lower()
    st.download_button(
        "⬇ Baixar prêmios e cupons (Excel)", type="primary",
        data=_excel({"Prêmios por cliente": premios, "Cupons para sorteio": cupons}),
        file_name=f"premios_{slug}_{hoje:%Y-%m-%d}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    st.markdown("**Prêmios por cliente**")
    st.dataframe(premios, hide_index=True, use_container_width=True)
    st.markdown("**Cupons numerados para sorteio**")
    st.dataframe(cupons, hide_index=True, use_container_width=True)


def _ir_para_admin(abrir: bool) -> None:
    st.session_state.ms_area_admin = abrir
    if abrir:
        st.query_params["admin"] = ""
    else:
        st.query_params.pop("admin", None)
    st.rerun()


def tela_admin(hoje: date) -> None:
    with st.container(key="ms_admin"):
        titulo, voltar = st.columns([5, 1])
        titulo.markdown('<p class="ms-titulo">Área administrativa · Marpe Star</p>', unsafe_allow_html=True)
        if voltar.button("← Voltar ao site", key="adm_voltar", use_container_width=True):
            _ir_para_admin(False)
        if not st.session_state.get("admin"):
            tela_admin_login()
            return

        topo, b_atualizar, b_sair = st.columns([4, 1, 1])
        topo.caption(f"Conectado como **{st.session_state.admin}** · dados de {_dt(hoje)}")
        if b_atualizar.button("↻ Atualizar", key="adm_atualizar", use_container_width=True):
            apurar_todos.clear()
            carregar_pedidos.clear()
            st.rerun()
        if b_sair.button("Sair", key="adm_sair", use_container_width=True):
            st.session_state.pop("admin", None)
            st.rerun()

        lista = [c for c in carregar_campanhas(_mtime(CAMPANHAS_CSV)) if c.status(hoje) != "futura"]
        ao_vivo = apurar_todos(_chave_dados(lista), hoje)
        rel = relatorio_com_fechamentos(ao_vivo, lista)

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Clientes cadastrados", len(ler_cadastros()))
        m2.metric("Campanhas em vigência", sum(c.status(hoje) == "ativa" for c in lista))
        m3.metric("Campanhas encerradas", sum(c.status(hoje) == "encerrada" for c in lista))
        m4.metric("Estrelas distribuídas", int(rel["ESTRELAS"].sum()) if not rel.empty else 0)

        aba_rel, aba_fech, aba_prem = st.tabs(["Relatório de pontos", "Fechamento", "Prêmios e sorteios"])
        with aba_rel:
            _aba_relatorio(rel, hoje)
        with aba_fech:
            _aba_fechamento(ao_vivo, lista, hoje)
        with aba_prem:
            _aba_premios(rel, lista, hoje)


# ---------------------------------------------------------------- carrossel de promoções
def imagens_carrossel(hoje: date) -> list[Path]:
    """Imagens do carrossel da tela de entrada, nesta ordem:
    1) lançamentos do mês: imagens/promoções/AAAA/MM/ - o nome do arquivo começa pelo CODPROMO
       (ex.: "2026000001.jpg"); a imagem sai do carrossel quando a campanha estiver encerrada;
    2) permanentes: imagens/promoções/permanente/ - sempre exibidas.
    """
    def listar(pasta: Path) -> list[Path]:
        if not pasta.is_dir():
            return []
        return sorted((p for p in pasta.iterdir() if p.suffix.lower() in EXT_IMAGEM), key=lambda p: p.name.lower())

    situacao = {c.codigo: c.status(hoje) for c in carregar_campanhas(_mtime(CAMPANHAS_CSV))}
    pasta_ano = PROMOCOES_DIR / str(hoje.year)
    do_mes = listar(pasta_ano / f"{hoje.month:02d}") or listar(pasta_ano / str(hoje.month))
    do_mes = [p for p in do_mes if situacao.get(re.match(r"\d*", p.stem).group()) != "encerrada"]
    return do_mes + listar(PROMOCOES_DIR / "permanente")


def _mover_carrossel(passo: int, total: int) -> None:
    st.session_state.ms_car_idx = (st.session_state.get("ms_car_idx", 0) + passo) % total
    st.session_state.ms_car_t = time.time()


@st.fragment(run_every=CARROSSEL_SEG)
def carrossel_promocoes() -> None:
    """Troca de imagem a cada CARROSSEL_SEG segundos (só este bloco é reexecutado) e pelas setas."""
    imagens = imagens_carrossel(date.today())
    if not imagens:
        return
    total = len(imagens)
    idx = st.session_state.get("ms_car_idx", 0) % total
    agora = time.time()
    if agora - st.session_state.get("ms_car_t", 0) >= CARROSSEL_SEG - 0.5:
        if "ms_car_t" in st.session_state:
            idx = (idx + 1) % total
        st.session_state.ms_car_t = agora
    st.session_state.ms_car_idx = idx

    with st.container(key="ms_carrossel"):
        st.image(str(imagens[idx]), use_container_width=True)
        if total > 1:
            st.button("‹", key="ms_car_ant", on_click=_mover_carrossel, args=(-1, total))
            st.button("›", key="ms_car_prox", on_click=_mover_carrossel, args=(1, total))
            pontos = "".join(f'<span class="{"ativo" if i == idx else ""}"></span>' for i in range(total))
            st.markdown(f'<div class="ms-car-pontos">{pontos}</div>', unsafe_allow_html=True)


# ---------------------------------------------------------------- app
def tela_entrada() -> None:
    """Tela sem login: carrossel de promoções e, abaixo, o cartão central (logo + login ou
    assistente de cadastro) sobre fundo claro."""
    modo = st.session_state.get("ms_modo") or "login"
    st.write("")
    _, faixa, _ = st.columns([1, 4, 1])
    with faixa:
        carrossel_promocoes()
    _, meio, _ = st.columns([1, 1.6, 1] if modo == "login" else [1, 3, 1])
    with meio:
        with st.container(key="ms_card"):
            st.markdown(f'<div class="ms-logo">{img_html(LOGO_COLORIDA, alt="Marpe Distribuidora")}</div>',
                        unsafe_allow_html=True)
            if modo == "login":
                st.markdown('<p class="ms-card-tit">Login do Cliente - Clube de Vantagens</p>',
                            unsafe_allow_html=True)
                tela_login()  # CNPJ + senha e "Esqueci minha senha"
                with st.container(key="ms_links"):
                    if st.button("Cadastrar minha empresa", key="ms_link_cadastro", type="tertiary"):
                        st.session_state.ms_modo = "cadastro"
                        st.rerun()
            else:
                st.markdown('<p class="ms-card-tit">Cadastro da Empresa - Clube de Vantagens</p>',
                            unsafe_allow_html=True)
                tela_cadastro()  # assistente de 5 etapas (CNPJ -> dados -> verificação -> senha -> concluído)
                with st.container(key="ms_links"):
                    if st.button("← Já tenho cadastro: entrar", key="ms_link_login", type="tertiary"):
                        st.session_state.ms_modo = "login"
                        st.rerun()
        with st.container(key="ms_rodape_login"):
            if st.button("🔒 Acesso interno", key="ms_link_interno", type="tertiary"):
                _ir_para_admin(True)
            st.markdown(f'<p class="ms-copy">© {date.today().year} Marpe Distribuidora - '
                        'Todos os direitos reservados.</p>', unsafe_allow_html=True)


def area_cliente(hoje: date) -> None:
    """Cliente logado: barra superior + banner de boas-vindas, pontuação, campanhas e rodapé."""
    c = st.session_state.logado
    nome = c.get("FANTASIA") or c.get("NOME")
    lista_campanhas = carregar_campanhas(_mtime(CAMPANHAS_CSV))

    with st.container(key="ms_topo"):
        logo, usuario = st.columns([2, 1], vertical_alignment="center")
        logo.markdown(img_html(LOGO_BRANCA, "ms-topo-logo", "Marpe Distribuidora"), unsafe_allow_html=True)
        with usuario.container(key="ms_usuario"):
            with st.popover(f"👤 {nome}", use_container_width=True):
                st.caption(f"CNPJ {formatar_cnpj(c.get('CNPJ', ''))}")
                if st.button("✏️ Meus dados", key="ms_menu_dados", use_container_width=True):
                    st.session_state.ms_editar_dados = True
                    st.rerun()
                if st.button("Sair", key="ms_menu_sair", use_container_width=True):
                    sair()
        st.markdown(
            f'<div class="ms-banner"><div class="ms-banner-marca">'
            f'{img_html(LOGO_BRANCA, "ms-banner-logo", "Marpe")}<span class="ms-star">STAR</span></div>'
            f'<p class="ms-banner-ola">Olá, {html.escape(nome)}!</p>'
            '<p class="ms-banner-sub">Bem-vindo ao seu Clube de Vantagens.</p></div>',
            unsafe_allow_html=True,
        )

    if st.session_state.get("ms_editar_dados"):
        with st.container(key="ms_painel_dados"):
            titulo, fechar = st.columns([5, 1], vertical_alignment="center")
            titulo.markdown('<p class="ms-titulo">Meus dados</p>', unsafe_allow_html=True)
            if fechar.button("✕ Fechar", key="ms_fechar_dados", use_container_width=True):
                for k in ("ms_editar_dados", "ms_dados_pendentes", "cod_novo_email"):
                    st.session_state.pop(k, None)
                st.rerun()
            tela_meus_dados()

    painel_pontuacao(c, lista_campanhas, hoje)
    painel_campanhas(lista_campanhas, hoje)
    st.image(str(FOOTER_IMG), use_container_width=True)


def main() -> None:
    """Monta a página conforme a situação do usuário:
    - Sem login (tela_entrada): cartão central com o logo, login por CNPJ/senha, "Esqueci minha senha",
      "Cadastrar minha empresa" (assistente de cadastro) e, abaixo do cartão, o link "Acesso interno".
    - Cliente logado (area_cliente): barra com logo e menu do cliente (Meus dados / Sair), banner de
      boas-vindas, painel "Minha Pontuação", painel "Campanhas" e rodapé (FOOTER_IMG).
    - Com "?admin" na URL (ou pelo link "Acesso interno"): cabeçalho (HEADER_IMG), área administrativa
      dentro do container "ms_meio" (fundo com imagem) e rodapé.
    As classes/keys usadas aqui (.st-key-ms_*) são estilizadas em estilo.css / aplicar_estilo().
    """
    aplicar_estilo(BACKGROUND_IMG)
    hoje = date.today()
    if "admin" in st.query_params:
        st.session_state.ms_area_admin = True
    if st.session_state.get("ms_area_admin"):
        st.image(str(HEADER_IMG), use_container_width=True)
        with st.container(key="ms_meio"):
            tela_admin(hoje)
        st.image(str(FOOTER_IMG), use_container_width=True)
        return
    if st.session_state.get("logado"):
        area_cliente(hoje)
    else:
        tela_entrada()


main()