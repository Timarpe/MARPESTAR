"""Estilo visual (CSS) do app Marpe Star.

Mantém a aplicação do app.py enxuta: app.py só chama aplicar_estilo();
toda a regra de CSS "estática" vive em estilo.css, ao lado deste arquivo.
"""
import base64
from pathlib import Path

import streamlit as st

_DIR = Path(__file__).resolve().parent
ESTILO_CSS = _DIR / "estilo.css"


@st.cache_data(show_spinner=False)
def imagem_base64(caminho: Path) -> str:
    return base64.b64encode(caminho.read_bytes()).decode()


def img_html(caminho: Path, classe: str = "", alt: str = "") -> str:
    """<img> embutido (base64), para usar dentro de blocos HTML do st.markdown."""
    mime = "image/png" if caminho.suffix.lower() == ".png" else "image/jpeg"
    return f'<img class="{classe}" alt="{alt}" src="data:{mime};base64,{imagem_base64(caminho)}">'


def aplicar_estilo(background_img: Path | None = None) -> None:
    """Injeta o CSS global (lido de estilo.css) na página.

    Se `background_img` for informado e existir, define essa imagem como fundo
    do bloco central da área administrativa (container key="ms_meio") e do banner
    de boas-vindas do cliente logado (.ms-banner). Esse trecho fica
    fora do estilo.css porque depende do conteúdo do arquivo (base64) em tempo
    de execução, e não é um CSS estático.
    """
    css = ESTILO_CSS.read_text(encoding="utf-8")
    st.markdown(f"<style>\n{css}\n</style>", unsafe_allow_html=True)

    if background_img and background_img.exists():
        fundo = f'url("data:image/jpeg;base64,{imagem_base64(background_img)}") center / cover no-repeat'
        st.markdown(
            f"""<style>.st-key-ms_meio {{background: {fundo}; border-radius: 12px; padding: 1.5rem;}}
            .ms-banner {{background: linear-gradient(90deg, rgba(17,30,54,.92) 0%, rgba(17,30,54,.55) 55%,
            rgba(17,30,54,0) 100%), {fundo};}}</style>""",
            unsafe_allow_html=True,
        )
