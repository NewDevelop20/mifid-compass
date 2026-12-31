---
title: MiFID Compass en directo
emoji: 🧭
colorFrom: indigo
colorTo: yellow
sdk: gradio
sdk_version: 6.34.0
python_version: 3.12.12
app_file: app.py
pinned: false
license: mit
short_description: Preguntas sobre MiFID II, con las fuentes citadas
models:
  - google/gemma-4-12B-it
  - BAAI/bge-m3
startup_duration_timeout: 1h
---

# MiFID Compass: demo en directo

Responde preguntas sobre la protección del inversor en MiFID II y cita las fuentes de cada
respuesta. La búsqueda y las comprobaciones son las del proyecto, y Gemma 4 12B redacta la respuesta.

- **No es asesoramiento jurídico ni de inversión.** Es un proyecto de portfolio, y el modelo puede equivocarse.
- **No escribas datos personales.** La aplicación no guarda las preguntas.
- **Sin los criterios de la CNMV.** No tienen licencia de reutilización, así que la demo puede no
  contestar a preguntas propias del mercado español.
- **Fuentes:** EUR-Lex, BOE y ESMA, con los avisos que aparecen al pie de la página. La licencia MIT
  cubre solo el código, no los textos.

La carpeta se genera con `python -m mifid_compass.demo.bundle`. No se edita a mano.
