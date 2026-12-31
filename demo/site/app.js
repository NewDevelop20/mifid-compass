"use strict";
// Renders data/examples.json (written by mifid_compass.demo.publish). The answers are LLM
// output, so everything is inserted as text, never as HTML.
{
  const $ = (id) => document.getElementById(id);
  const el = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children);
    return node;
  };
  const CONFIDENCE = { high: "alta", medium: "media", low: "baja" };
  const LANGUAGES = { es: "español", en: "inglés" };
  const ABSTENTIONS = {
    out_of_scope: "El sistema no responde: la pregunta queda fuera de su alcance.",
    llm: "El modelo decidió no responder.",
    no_context: "El sistema no responde: no encontró textos relacionados.",
    no_valid_citations: "El sistema no responde: no pudo respaldar la respuesta con citas.",
  };
  const decimal = (n, digits = 0) =>
    n.toLocaleString("es-ES", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const percent = (n) => `${decimal(n * 100)} %`;

  let data;
  let lastMarker; // where "back to the answer" returns

  // --- answer ------------------------------------------------------------------------------

  function marker(id, numbers) {
    const n = numbers.get(id);
    const button = el("button", { type: "button", className: "cite", textContent: n });
    button.dataset.source = id;
    button.setAttribute("aria-label", `Ver la fuente ${n}`);
    button.setAttribute("aria-pressed", "false");
    button.addEventListener("click", () => {
      lastMarker = button;
      select(id, true);
    });
    return button;
  }

  /** Text with its [S3] markers turned into buttons and **bold** into <strong>. A run of
   *  markers stays on one line with the last word before it and the punctuation after it. */
  function inline(text, numbers) {
    return text.split(/(\S*\s*(?:\[S\d+\]\s*)+[.,;:)]*|\*\*[^*]+\*\*)/).filter(Boolean).map((part) => {
      const run = part.match(/^(\S*?)\s*((?:\[S\d+\]\s*)+)([.,;:)]*)$/);
      if (run) {
        const ids = [...run[2].matchAll(/S\d+/g)].map((m) => m[0]);
        const group = el("span", { className: "cited" },
          run[1], ...ids.map((id) => marker(id, numbers)), run[3]);
        return ids.length > 4 ? el("span", {}, ...group.childNodes)
          : /\s$/.test(run[2]) && !run[3] ? el("span", {}, group, " ") : group;
      }
      return part.startsWith("**") ? el("strong", { textContent: part.slice(2, -2) }) : part;
    });
  }

  /** Paragraphs and lists: the only Markdown the prompt produces. */
  function answerBlocks(text, numbers) {
    const blocks = [];
    for (const line of text.split("\n").map((l) => l.trim()).filter(Boolean)) {
      const item = line.match(/^(?:(\d+)\.|[-*•])\s+(.*)$/);
      if (!item) {
        blocks.push(el("p", {}, ...inline(line, numbers)));
        continue;
      }
      const tag = item[1] ? "OL" : "UL";
      if (blocks.at(-1)?.tagName !== tag) {
        blocks.push(el(tag, item[1] ? { start: Number(item[1]) } : {}));
      }
      blocks.at(-1).append(el("li", {}, ...inline(item[2], numbers)));
    }
    return blocks;
  }

  // --- sources -----------------------------------------------------------------------------

  function passage(citation) {
    const { text, highlights } = citation; // [start, end] of each literal fragment of the quote
    // collapsed: the paragraph with the quote (or the first one)
    const from = highlights.length ? text.lastIndexOf("\n", highlights[0][0]) + 1 : 0;
    const next = text.indexOf("\n", highlights.at(-1)?.[1] ?? 0);
    const to = next === -1 ? text.length : next;

    const box = el("div", { className: "passage", lang: citation.language });
    const draw = (full) => {
      const [a, b] = full ? [0, text.length] : [from, to];
      const parts = [];
      let at = a;
      for (const [start, end] of highlights) {
        parts.push(text.slice(at, start), el("mark", { textContent: text.slice(start, end) }));
        at = end;
      }
      parts.push(text.slice(at, b));
      box.classList.toggle("full", full);
      if (full) box.tabIndex = 0;
      else box.removeAttribute("tabindex");
      box.replaceChildren(...parts);
      const mark = box.querySelector("mark");
      if (full && mark) box.scrollTop = mark.offsetTop - box.offsetTop - 60;
    };
    draw(false);
    if (from === 0 && to === text.length) return { box };

    const toggle = el("button", { type: "button", textContent: "Ver todo el texto recuperado" });
    toggle.setAttribute("aria-expanded", "false");
    toggle.addEventListener("click", () => {
      const full = toggle.getAttribute("aria-expanded") === "false";
      toggle.setAttribute("aria-expanded", String(full));
      toggle.textContent = full ? "Ver solo el fragmento" : "Ver todo el texto recuperado";
      draw(full);
    });
    return { box, toggle };
  }

  function sourceItem(citation, number) {
    const links = el("div", { className: "links" });
    const body = el("div", {},
      el("h3", { textContent: citation.title }),
      el("p", { className: "where", textContent:
        `${citation.citation} · ${citation.layer} · en ${LANGUAGES[citation.language] ?? citation.language}` }));
    if (citation.text === null) {
      body.append(el("p", { className: "note", textContent: data.withheld_notice }));
    } else {
      const { box, toggle } = passage(citation);
      body.append(box);
      if (citation.quote && !citation.highlights.length) {
        body.append(el("p", { className: "note", textContent:
          "La cita que dio el modelo no aparece literalmente en este texto, así que no se resalta." }));
      }
      if (toggle) links.append(toggle);
    }
    if (citation.url?.startsWith("https://")) {
      links.append(el("a", { href: citation.url, target: "_blank", rel: "noopener",
        textContent: "Documento oficial" }));
    }
    const back = el("button", { type: "button", className: "back", textContent: "Volver a la respuesta" });
    back.addEventListener("click", () => {
      lastMarker?.scrollIntoView({ block: "center" });
      lastMarker?.focus({ preventScroll: true });
    });
    links.append(back);
    body.append(links);
    const item = el("li", {}, el("div", { className: "src" },
      el("span", { className: "num", textContent: number }), body));
    item.dataset.source = citation.source_id;
    return item;
  }

  function select(id, scroll) {
    for (const b of document.querySelectorAll(".cite")) {
      b.setAttribute("aria-pressed", String(b.dataset.source === id));
    }
    for (const li of $("source-list").children) {
      const on = li.dataset.source === id;
      li.classList.toggle("on", on);
      if (on && scroll) li.scrollIntoView({ block: "nearest" });
    }
  }

  // --- page --------------------------------------------------------------------------------

  function show(example) {
    const numbers = new Map(example.citations.map((c, i) => [c.source_id, String(i + 1)]));
    const lang = example.id.endsWith("-en") ? "en" : "es";
    $("question").textContent = example.question;
    $("question").lang = lang;
    $("state").textContent = example.abstained ? ABSTENTIONS[example.abstention_reason] ?? "" : "";
    $("answer").lang = lang;
    $("answer").replaceChildren(...answerBlocks(example.answer, numbers));
    const used = example.citations.length;
    $("meta").textContent = example.abstained ? "" :
      `Confianza ${CONFIDENCE[example.confidence]}, según el propio modelo. ` +
      `Cita ${used} de los ${example.source_count} textos encontrados.`;
    $("note").replaceChildren(...(example.note
      ? [el("strong", { textContent: "Qué falla aquí. " }), example.note] : []));
    $("sources").hidden = used === 0;
    $("source-list").replaceChildren(
      ...example.citations.map((c) => sourceItem(c, numbers.get(c.source_id))));
    for (const a of $("questions").querySelectorAll("a")) {
      if (a.hash === `#${example.id}`) {
        a.setAttribute("aria-current", "true");
        const list = $("questions"); // on a phone the list scrolls sideways
        list.scrollLeft = a.offsetLeft - list.offsetLeft - 16;
      }
      else a.removeAttribute("aria-current");
    }
  }

  const current = () =>
    data.examples.find((e) => `#${e.id}` === location.hash) ?? data.examples[0];

  function metrics(m) {
    const rows = [
      [percent(m.faithfulness), "de lo que afirma está respaldado por el texto que cita, según el juez"],
      [`${decimal(m.answer_correctness, 2)} de 1`, "de coincidencia con la respuesta oficial: a menudo la deja incompleta o se centra en otro aspecto"],
      [percent(m.false_abstention), "de las preguntas válidas se quedan sin respuesta"],
      [`${m.scope_rejected} de ${m.scope_questions}`, "preguntas ajenas a la protección del inversor rechazadas, en una prueba aparte"],
    ];
    document.querySelector("[data-m=questions]").textContent = m.questions;
    $("metrics").replaceChildren(...rows.map(([value, label]) =>
      el("div", {}, el("dt", { textContent: value }), el("dd", { textContent: label }))));
  }

  function start(loaded) {
    data = loaded;
    $("questions").replaceChildren(...data.examples.map((e) =>
      el("li", {}, el("a", { href: `#${e.id}`, textContent: e.topic, title: e.question }))));
    metrics(data.metrics);
    const date = new Date(data.generated_at).toLocaleDateString("es-ES", { dateStyle: "long" });
    $("generated").textContent = `Generadas el ${date} con ${data.model}.`;
    $("notices").replaceChildren(...Object.values(data.notices).map((n) =>
      el("li", { textContent: n })));
    show(current());
    addEventListener("hashchange", () => {
      show(current());
      $("question").focus({ preventScroll: true });
      $("example").scrollIntoView({ block: "nearest" });
    });
  }

  fetch("data/examples.json")
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
    .then(start)
    .catch((error) => {
      console.error(error);
      $("question").textContent = "No se han podido cargar los ejemplos";
      $("state").textContent = "Recarga la página para volver a intentarlo.";
    });
}
