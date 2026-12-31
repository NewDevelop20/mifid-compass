# Security review (Phase 8)

Reviewed on 2026-12-22, before the public demo.

## Checked

| Area | Result |
|---|---|
| Secrets in git | gitleaks over the whole history: none. Its only hits were the sha256 keys of the LLM call cache, allowed in `.gitleaks.toml`. Now runs on every PR (`security.yml`) |
| `.env` | Ignored by git and by the Docker build context; never committed |
| CI permissions | Read-only `GITHUB_TOKEN`. LLM keys are only passed to one step, on `main`, never on a pull request. `pull_request_target` is not used |
| Dependencies | `filelock` updated to 4.3.0 (several advisories). Two advisories accepted, see below. Audited weekly |
| Network exposure | Docker Compose published Qdrant, the API and the UI on every interface without authentication. They are now bound to `127.0.0.1` |
| Input limits | `/ask` accepts 3 to 1,000 characters and `k` up to 100 |
| Prompt injection | A question can change the wording of an answer, but it cannot invent a citation (ids are resolved against the sources, ADR 0010), and the model has no tools or secrets to leak |

## Accepted advisories

- **CVE-2026-145808 (`transformers` < 5.25.0):** affects the `transformers serve` command, which
  the project does not use. To be updated together with a retrieval re-evaluation.
- **CVE-2026-137940 (`pillow` 13.0.0):** affects `ImageMath` on crafted TIFF files. Pillow comes
  with Streamlit and the project processes no images. No fixed version was listed.

## Open for the public demo

- The demo must not hold an LLM key: visitors would spend the author's quota, and the Gemini
  free tier does not allow serving users in the EEA.
- Set `capture_content: false` (`configs/observability.yaml`) so visitors' questions are not
  stored. It is `true` by default for local use.
- Fix `k` and limit the queue and the GPU time per answer.
- The containers run as root. That is acceptable for the local stack, but not for a public host.
