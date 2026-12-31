"""MiFID Compass demo UI: a thin Streamlit client of the HTTP API (ADR 0012).

Run (with the API on :8000):
    uv run streamlit run app/ui.py

MIFID_API_URL points at the API (default http://localhost:8000). The UI never imports the
retrieval pipeline: the API is the only contract, so this image needs no torch.
"""

import os

import streamlit as st

from mifid_compass.api.client import ApiClient, ApiError, layer_label, status_line, usage_line

API_URL = os.environ.get("MIFID_API_URL", "http://localhost:8000")
EXAMPLES = [
    "¿Qué información debe obtener una empresa para evaluar la idoneidad de un cliente?",
    "¿Puede una empresa que presta asesoramiento independiente recibir incentivos?",
    "¿Qué información sobre costes y gastos hay que facilitar antes de prestar el servicio?",
    "¿Qué debe hacer un productor para definir el mercado destinatario de un producto?",
]

st.set_page_config(page_title="MiFID Compass", page_icon="🧭", layout="wide")


@st.cache_resource
def client() -> ApiClient:
    return ApiClient(API_URL)


with st.sidebar:
    st.header("🧭 MiFID Compass")
    st.caption("Respuestas citadas sobre protección del inversor en MiFID II, "
               "actos delegados, directrices y Q&A de ESMA.")  # fmt: skip
    try:
        health = client().health()
        if health.status == "ok":
            st.success(f"API OK · {health.model}")
            st.caption(f"Prompt {health.prompt_version} · colección {health.collection}")
        else:
            st.error(f"API no disponible: {health.detail}")
    except Exception as e:  # the API may not be up yet
        st.error(f"No se puede conectar con la API en {API_URL}: {e}")
    k = st.slider("Fragmentos recuperados (k)", min_value=10, max_value=100, value=50, step=10)
    st.divider()
    st.caption("⚠️ Proyecto de portfolio. Las respuestas son informativas y no constituyen "
               "asesoramiento jurídico.")  # fmt: skip

st.title("Pregunta sobre MiFID II")
example = st.selectbox("Ejemplos", ["", *EXAMPLES], index=0)
# a form: the text is sent with the button (a plain text_area only updates on blur)
with st.form("ask"):
    question = st.text_area("Pregunta", value=example, height=100,
                            placeholder="Escribe tu pregunta en español o en inglés")  # fmt: skip
    submitted = st.form_submit_button("Preguntar", type="primary")

if submitted and len(question.strip()) < 3:
    st.warning("Escribe una pregunta de al menos 3 caracteres.")
elif submitted:
    with st.spinner("Buscando en las fuentes y redactando la respuesta…"):
        try:
            response = client().ask(question.strip(), k=k)
        except ApiError as e:
            st.error(f"La API devolvió un error ({e.status_code}): {e.detail}")
            st.stop()
        except Exception as e:
            st.error(f"No se pudo completar la consulta: {e}")
            st.stop()

    result = response.result
    if result.abstained:
        st.warning(result.answer)
    else:
        st.markdown(result.answer)
    st.caption(status_line(result))
    for warning in result.warnings:
        st.caption(f"Aviso: {warning}")

    if response.sources:
        st.subheader(f"Fuentes citadas ({len(response.sources)})")
        quotes = {c.source_id: c.quote for c in result.citations}
        for src in response.sources:
            with st.expander(f"[{src.source_id}] {src.title} · {src.citation}"):
                st.caption(f"{layer_label(src.layer)} · idioma: {src.language}")
                if quotes.get(src.source_id):
                    st.markdown(f"> {quotes[src.source_id]}")
                st.text(src.text)

    st.divider()
    st.caption(usage_line(response) + (f" · traza {response.trace_id}"
                                        if response.trace_id else ""))  # fmt: skip
