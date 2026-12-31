# Retrieval ablation

Unit-level retrieval metrics on the golden set (held-out ESMA / CNMV Q&As), one row per
run of `python -m mifid_compass.eval.retrieval`. A run adds or updates its own row; the
rows of runs whose JSON report is not on this machine (they are not in git) are kept.
Each metric: mean [95% bootstrap interval over the items]. `split`: dev / test of
`eval/golden/golden_split.yaml` (ADR 0006); `all` = the whole golden set (Phase 3).
`strategy`: layered retrieval and reranking of configs/retrieval.yaml (ADR 0007);
`p50 ms`: median retrieval latency per query (embedding + search + rerank, CPU).
Compare two runs with `python -m mifid_compass.eval.compare A.json B.json`.

| label | split | chunker | mode | strategy | n | R@5 | R@10 | MRR | nDCG@10 | p50 ms | fecha |
|---|---|---|---|---|---|---|---|---|---|---|---|
| structural-dense | all | structural | dense | baseline | 68 | 0,222 [0,16-0,30] | 0,393 [0,31-0,47] | 0,238 [0,18-0,30] | 0,234 [0,18-0,29] | – | 2026-11-04 |
| structural-sparse | all | structural | sparse | baseline | 68 | 0,183 [0,12-0,25] | 0,290 [0,21-0,37] | 0,182 [0,13-0,23] | 0,173 [0,12-0,22] | – | 2026-11-04 |
| structural-hybrid | all | structural | hybrid | baseline | 68 | 0,234 [0,16-0,31] | 0,330 [0,25-0,42] | 0,210 [0,16-0,27] | 0,200 [0,15-0,25] | – | 2026-11-04 |
| fixed-hybrid | all | fixed | hybrid | baseline | 68 | 0,143 [0,09-0,21] | 0,273 [0,20-0,36] | 0,207 [0,14-0,29] | 0,171 [0,12-0,23] | – | 2026-11-04 |
| structural-dense-es | all | structural | dense | baseline | 68 | 0,237 [0,16-0,32] | 0,392 [0,31-0,48] | 0,228 [0,17-0,30] | 0,235 [0,18-0,30] | – | 2026-11-04 |
| structural-dense-consolidated-dev | dev | structural | dense | baseline | 45 | 0,211 [0,13-0,31] | 0,365 [0,27-0,47] | 0,237 [0,16-0,33] | 0,232 [0,16-0,32] | – | 2026-11-05 |
| structural-sparse-consolidated-dev | dev | structural | sparse | baseline | 45 | 0,133 [0,07-0,21] | 0,213 [0,14-0,30] | 0,153 [0,10-0,22] | 0,134 [0,08-0,19] | – | 2026-11-05 |
| structural-hybrid-consolidated-dev | dev | structural | hybrid | baseline | 45 | 0,206 [0,13-0,30] | 0,298 [0,20-0,41] | 0,204 [0,14-0,29] | 0,194 [0,12-0,28] | – | 2026-11-05 |
| fixed-hybrid-consolidated-dev | dev | fixed | hybrid | baseline | 45 | 0,200 [0,12-0,28] | 0,289 [0,19-0,39] | 0,226 [0,15-0,32] | 0,192 [0,13-0,26] | – | 2026-11-05 |
| structural-dense-quota-consolidated-dev | dev | structural | dense | quota | 45 | 0,241 [0,16-0,34] | 0,417 [0,32-0,53] | 0,248 [0,17-0,34] | 0,258 [0,19-0,35] | 325 | 2026-11-05 |
| structural-hybrid-quota-consolidated-dev | dev | structural | hybrid | quota | 45 | 0,235 [0,16-0,33] | 0,417 [0,31-0,53] | 0,219 [0,16-0,30] | 0,247 [0,17-0,33] | 321 | 2026-11-05 |
| structural-dense-layer_rrf-consolidated-dev | dev | structural | dense | layer_rrf | 45 | 0,281 [0,20-0,38] | 0,394 [0,30-0,50] | 0,409 [0,29-0,54] | 0,313 [0,23-0,41] | 357 | 2026-11-05 |
| structural-dense-baseline-consolidated-dev | dev | structural | dense | baseline | 45 | 0,211 [0,13-0,31] | 0,365 [0,27-0,47] | 0,237 [0,16-0,33] | 0,232 [0,16-0,32] | 273 | 2026-11-05 |
| structural-hybrid-baseline-consolidated-dev | dev | structural | hybrid | baseline | 45 | 0,206 [0,13-0,30] | 0,298 [0,20-0,41] | 0,204 [0,14-0,29] | 0,194 [0,12-0,28] | 304 | 2026-11-05 |
| structural-hybrid-layer_rrf+rerank30-fused-consolidated-dev | dev | structural | hybrid | layer_rrf+rerank30-fused | 45 | 0,272 [0,18-0,38] | 0,454 [0,34-0,57] | 0,214 [0,15-0,29] | 0,250 [0,18-0,32] | 21645 | 2026-11-05 |
| structural-hybrid-layer_rrf+rerank15-layer-consolidated-dev | dev | structural | hybrid | layer_rrf+rerank15-layer | 45 | 0,352 [0,25-0,46] | 0,424 [0,31-0,54] | 0,481 [0,36-0,62] | 0,365 [0,27-0,47] | 23594 | 2026-11-05 |
| structural-hybrid-layer_rrf+rerank10-256-fused-consolidated-dev | dev | structural | hybrid | layer_rrf+rerank10-fused | 45 | 0,298 [0,20-0,40] | 0,402 [0,30-0,51] | 0,286 [0,20-0,39] | 0,275 [0,19-0,37] | 5059 | 2026-11-05 |
| structural-hybrid-layer_rrf+rerank5-256-layer-consolidated-dev | dev | structural | hybrid | layer_rrf+rerank5-layer | 45 | 0,300 [0,21-0,41] | 0,402 [0,30-0,51] | 0,386 [0,27-0,51] | 0,305 [0,22-0,40] | 5270 | 2026-11-05 |
| structural-hybrid-layer_rrf+rerank3-256-layer-consolidated-dev | dev | structural | hybrid | layer_rrf+rerank3-layer | 45 | 0,328 [0,23-0,44] | 0,402 [0,30-0,51] | 0,384 [0,27-0,52] | 0,312 [0,22-0,41] | 3259 | 2026-11-05 |
| structural-hybrid-layer_rrf-consolidated-dev | dev | structural | hybrid | layer_rrf | 45 | 0,328 [0,23-0,44] | 0,402 [0,30-0,51] | 0,452 [0,33-0,58] | 0,339 [0,24-0,44] | 616 | 2026-11-05 |
| structural-hybrid-layer_rrf+cited-consolidated-dev | dev | structural | hybrid | layer_rrf+cited | 45 | 0,372 [0,27-0,48] | 0,420 [0,31-0,53] | 0,547 [0,41-0,69] | 0,394 [0,30-0,50] | 567 | 2026-11-05 |
| structural-hybrid-layer_rrf+cited+graph3x3-consolidated-dev | dev | structural | hybrid | layer_rrf+cited+graph3x3 | 45 | 0,331 [0,23-0,44] | 0,419 [0,31-0,53] | 0,546 [0,41-0,69] | 0,391 [0,29-0,49] | 654 | 2026-11-05 |
| structural-hybrid-layer_rrf+cited+graph5x5-consolidated-dev | dev | structural | hybrid | layer_rrf+cited+graph5x5 | 45 | 0,372 [0,27-0,48] | 0,413 [0,31-0,52] | 0,544 [0,40-0,69] | 0,390 [0,29-0,49] | 742 | 2026-11-05 |
| structural-hybrid-layer_rrf+cited+graph10x5-consolidated-dev | dev | structural | hybrid | layer_rrf+cited+graph10x5 | 45 | 0,372 [0,27-0,48] | 0,420 [0,31-0,53] | 0,543 [0,40-0,69] | 0,394 [0,30-0,50] | 722 | 2026-11-05 |
| structural-hybrid-layer_rrf+cited+graph3x3-promote-consolidated-dev | dev | structural | hybrid | layer_rrf+cited+graph3x3 | 45 | 0,430 [0,32-0,54] | 0,496 [0,37-0,61] | 0,554 [0,42-0,70] | 0,436 [0,33-0,54] | 622 | 2026-11-05 |
| structural-hybrid-layer_rrf+cited+graph5x5-promote-consolidated-dev | dev | structural | hybrid | layer_rrf+cited+graph5x5 | 45 | 0,372 [0,27-0,48] | 0,515 [0,39-0,64] | 0,548 [0,41-0,69] | 0,436 [0,33-0,54] | 708 | 2026-11-05 |
| structural-hybrid-default-es-consolidated-dev | dev | structural | hybrid | layer_rrf+cited+graph5x5 | 45 | 0,393 [0,29-0,51] | 0,467 [0,36-0,59] | 0,556 [0,42-0,69] | 0,420 [0,32-0,53] | 731 | 2026-11-05 |
| structural-hybrid-default+bilingual-es-consolidated-dev | dev | structural | hybrid | layer_rrf+bilingual+cited+graph5x5 | 45 | 0,391 [0,28-0,51] | 0,494 [0,38-0,61] | 0,534 [0,41-0,66] | 0,425 [0,32-0,53] | 10298 | 2026-11-05 |
| phase4-default-consolidated-test | test | structural | hybrid | layer_rrf+cited+graph5x5 | 23 | 0,362 [0,22-0,50] | 0,449 [0,30-0,59] | 0,523 [0,36-0,69] | 0,399 [0,26-0,53] | 1827 | 2026-11-06 |
| structural-hybrid-baseline-consolidated-test | test | structural | hybrid | baseline | 23 | 0,290 [0,17-0,43] | 0,428 [0,30-0,57] | 0,257 [0,18-0,35] | 0,251 [0,17-0,34] | 245 | 2026-11-06 |
| p6-default-es | dev | structural | hybrid | layer_rrf+cited+graph5x5 | 45 | 0,393 [0,29-0,51] | 0,467 [0,36-0,59] | 0,556 [0,42-0,69] | 0,420 [0,32-0,53] | 1936 | 2026-12-18 |
| p6-eu-national-es | dev | structural | hybrid | layer_rrf+cited+graph5x5[eu_norms/national/supervision] | 45 | 0,381 [0,28-0,49] | 0,439 [0,34-0,55] | 0,551 [0,42-0,68] | 0,409 [0,31-0,51] | 2475 | 2026-12-18 |
| p6-graph-eu-es | dev | structural | hybrid | layer_rrf+cited+graph5x5-level_1/level_2 | 45 | 0,393 [0,29-0,51] | 0,480 [0,37-0,59] | 0,561 [0,43-0,69] | 0,426 [0,32-0,53] | 1988 | 2026-12-18 |
| p6-eu-national-graph-eu-es | dev | structural | hybrid | layer_rrf+cited+graph5x5-level_1/level_2[eu_norms/national/supervision] | 45 | 0,381 [0,28-0,49] | 0,454 [0,35-0,56] | 0,554 [0,42-0,68] | 0,416 [0,32-0,52] | 2265 | 2026-12-18 |
| g2-dense-dev | dev | structural | dense | baseline | 43 | 0,221 [0,15-0,31] | 0,359 [0,26-0,46] | 0,246 [0,17-0,34] | 0,236 [0,17-0,32] | 580 | 2026-12-22 |
| g2-hybrid-dev | dev | structural | hybrid | baseline | 43 | 0,215 [0,13-0,30] | 0,289 [0,20-0,38] | 0,215 [0,15-0,29] | 0,197 [0,12-0,27] | 736 | 2026-12-22 |
| g2-layers-dev | dev | structural | hybrid | layer_rrf | 43 | 0,343 [0,24-0,45] | 0,424 [0,32-0,53] | 0,470 [0,34-0,60] | 0,356 [0,26-0,45] | 1467 | 2026-12-22 |
| g2-citations-dev | dev | structural | hybrid | layer_rrf+cited | 43 | 0,393 [0,29-0,50] | 0,444 [0,34-0,55] | 0,570 [0,44-0,70] | 0,416 [0,31-0,52] | 1537 | 2026-12-22 |
| g2-default-dev | dev | structural | hybrid | layer_rrf+cited+graph5x5 | 43 | 0,393 [0,29-0,50] | 0,512 [0,40-0,63] | 0,570 [0,44-0,70] | 0,448 [0,35-0,56] | 2344 | 2026-12-22 |
| g2-default-es-dev | dev | structural | hybrid | layer_rrf+cited+graph5x5 | 43 | 0,415 [0,31-0,52] | 0,469 [0,36-0,59] | 0,577 [0,44-0,72] | 0,435 [0,33-0,54] | 1970 | 2026-12-22 |
| g2-fixed-dev | dev | fixed | hybrid | baseline | 43 | 0,186 [0,12-0,26] | 0,271 [0,18-0,37] | 0,212 [0,14-0,29] | 0,178 [0,12-0,25] | 532 | 2026-12-22 |
| p8-full-dev | dev | structural | hybrid | layer_rrf+cited+graph5x5 | 43 | 0,415 [0,31-0,52] | 0,469 [0,36-0,59] | 0,577 [0,44-0,72] | 0,435 [0,33-0,54] | 2554 | 2026-12-28 |
| p8-public-dev | dev | structural | hybrid | layer_rrf+cited+graph5x5 | 43 | 0,415 [0,31-0,52] | 0,471 [0,36-0,58] | 0,576 [0,44-0,71] | 0,435 [0,33-0,54] | 1967 | 2026-12-28 |
| p8-public-tf527-dev | dev | structural | hybrid | layer_rrf+cited+graph5x5 | 43 | 0,415 [0,31-0,52] | 0,471 [0,36-0,58] | 0,576 [0,44-0,71] | 0,435 [0,33-0,54] | 2313 | 2026-12-28 |
