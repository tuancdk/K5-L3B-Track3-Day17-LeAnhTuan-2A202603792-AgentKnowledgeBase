# Báo cáo Lab Day 17 — Agent Knowledge Base

**Họ tên:** Lê Anh Tuấn · **MSSV:** 2A202603792 · **Provider / model:** `LLM_PROVIDER=openai`, `MODEL_STRONG=gpt-6.1-terra`, `MODEL_FAST=gpt-6-luna`

## 0. Đọc repo (mục 0.1)

1. **Công bằng:** mọi hệ thống gọi chung `llm.chat()` (cùng model, cùng `max_tokens`) và trả lời bằng chung `generate()` + `ANSWER_SYSTEM`; chỉ context khác nhau. Cache hit vẫn cộng token và phát lại latency gốc, nên chạy lại cho cùng số liệu; `run_one` reset bộ đếm trước khi gọi judge nên chi phí judge không tính vào hệ thống. **Token song song:** `usage()` là bộ đếm riêng của từng thread; `imap()`/`pmap()` cộng (`_merge()`, có `_lock`) token của mỗi worker vào bộ đếm của thread gọi. Giới hạn: agentic dùng thêm model fast, context dài khác nhau (flat ~1 000, graph ~2 500 token), judge cùng model với generator.
2. **Metadata:** `url`, `title`, `section`, `prev`, `next`, `links`, `symbols` (+ `slug`, `markdown`). `links`/`next` → tool `follow_links` (Part 3) và cạnh `LINKS_TO`/`NEXT` (Part 5); `symbols` → `MENTIONS`/`MEMBER_OF` (Part 5) và seed GraphRAG (Part 6); `section` → Part 1, Part 4b, `IN_SECTION`; `prev` chỉ dùng lúc crawl. Anchor API timeline bị bỏ qua nên 76/110 trang không có symbol.
3. **Loại câu:** single_hop 13, multi_hop 4, cross_component 3, aggregation 2, unanswerable 2, conflict 1. **Dự đoán (trước khi chạy benchmark):** flat thua ở **cross_component**, vì cần hai trang ở hai phần khác nhau mà top-6 thường chỉ lấy đủ một phía.

## 1. Khám phá corpus

| Section | timeline-js | timeline-react | examples | features | installing | basics | best-practices | integrations | about | graph-nexus | site | **Tổng** |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Số trang | 24 | 21 | 13 | 12 | 10 | 8 | 7 | 6 | 5 | 3 | 1 | **110** |

Dài nhất / ngắn nhất: `graph-nexus-timeline-js-api` (41 246 ký tự) / `examples-teammessages` (105) · Cặp gần trùng (shingle 5 từ ≥ 0,5): **17**, trong đó 16 là `timeline-react-*` ↔ `timeline-js-*` · Top symbol: `Chart.load` 12 trang, `Chart.layout` 10, `Chart.foreground` 8.

**Nhận xét:** ba đặc điểm cùng gây khó cho retrieval theo chunk. **Trùng lặp** (16 cặp JS/React, Jaccard 0,52–0,98): bản sao chiếm chỗ trong top-k. **Thông tin rải nhiều trang** ("pdf" trên 12 trang, "map mode" 16): mỗi chunk chỉ chứa một mảnh. **Mâu thuẫn** (`features-pdf-export` "None… built into Nexus" vs `about-security` "requires importing PDFKit"): retrieval không biết hai đoạn trái nhau, lấy một phía thì trả lời một phía.

## 2. Chunking, BM25, flat RAG

| Câu hỏi | Gold page | `fixed` top-6 | `heading` top-6 |
|---|---|---|---|
| q06 | features-self-links, features-graph-centrality | 2/2, hạng 2 | 2/2, hạng 1 |
| q09 | basics-map-mode, basics-combos | 1/2, hạng 2 | 1/2, hạng 1 |
| q11 | features-pdf-export, about-security, integrations-third-party-libraries | **2/3**, hạng 2 | **3/3**, hạng 1 |
| q13 | timeline-js-migration | 1/1, hạng 2 | 1/1, hạng 1 |
| q18 | about-deprecation-process, installing-upgrading | 1/2, hạng 2 | 1/2, **hạng 4** |
| **23 câu có gold** | | recall 0,92 · gold ở hạng 1: 17/23 | recall 0,93 · gold ở hạng 1: **21/23** |

("hạng" = hạng của chunk gold đầu tiên; heading 808 chunk, trung vị 386 ký tự; fixed 499 chunk, 1 200 ký tự.)

**Breadcrumb** đưa chủ đề section vào chính chunk: ở q01, heading xếp "WebGL > How to check if your environment supports WebGL" ở hạng 1, fixed trả về phần mở đầu `webgl#0`. **Tokenizer** tách `GraphNexus.webGLSupport()` thành `webglsupport`, `web`, `gl`, `support`…, nên câu hỏi viết tên API hay lời thường đều khớp. Mặt trái: chunk nhỏ khiến nhiều chunk cùng trang chiếm top-6 (q18: hạng 4 so với 2). **Kết luận:** heading chủ yếu giúp xếp hạng, còn độ phủ gần như bằng fixed.

## 3. Agentic loop

| Câu | Số bước | Chuỗi hành động | Dừng vì |
|---|---|---|---|
| q01 | 1 | `answer` | judge: đủ |
| q13 | 2 | `open_page(graph-nexus-timeline-js-migration)` → `answer` | judge: đủ |
| q24 | 3 | `search` ×3 (added 1, 2, **0**) | kẹt → "The documentation does not cover this." |

Không câu nào trong 25 câu judge chọn `follow_links`; q25 hết `max_steps`.

| | LLM calls | tokens vào / ra | latency (s) | USD / câu |
|---|---|---|---|---|
| flat | 1,0 | 999 / 65 | 3,41 | 0,0027 |
| agentic | 2,4 | 2 196 / 212 | 6,07 | 0,0026 |

Agentic tốn ~2,4× lời gọi và ~1,8× latency nhưng USD gần bằng flat, vì judge chạy model fast và search ban đầu chỉ k=4. Điểm yếu là judge **tự tin quá sớm**: 20/25 câu dừng ở bước 1, kể cả q09 (mới 1/2 gold → 0,5, flat được 1,0) và q11 (chưa lấy `pdf-export` → một phía). Agentic **không đáng** đánh đổi: accuracy bằng flat (86 %) mà chậm hơn ~1,8×.

## 4. Compiled wiki

- Dòng `CONFLICT:` tìm được:
  > **export**: CONFLICT: PDF export requires no extra dependencies [graph-nexus-features-pdf-export] vs PDF chart export requires PDFKit and optionally SVG-to-PDFKit as third-party plugins [graph-nexus-about-security].

  Kiểm tra trên trang gốc — mâu thuẫn là thật: `features-pdf-export` dòng 20 "None. The PDF writer is built into Nexus…"; `about-security` dòng 27 "requires importing PDFKit and optionally SVG-to-PDFKit"; `integrations-third-party-libraries` dòng 25 "PDF export uses PDFKit…". Ở q11 chỉ wiki nêu được mâu thuẫn (1,0; mọi hệ thống khác 0,5), vì bước biên dịch đặt fact của nhiều trang cạnh nhau trong một prompt. Trong 16 dòng `CONFLICT:` của `_lint.md` có cả mâu thuẫn thật khác (obfuscation, `showEventFolds`) lẫn dương tính giả ("không định nghĩa biến global" vs bản UMD tạo global — khác phạm vi ESM/UMD), và kết quả lint thay đổi giữa hai lần build (19 → 18 dòng). Wiki **không đáng** chi phí index cho corpus này: ngoài mâu thuẫn, accuracy tổng thấp nhất (72 %, single_hop 69 %).
- Chi phí index wiki: **132** lời gọi (110 fast + 22 strong), **205 693 / 64 894** token, 0,42 USD (giá placeholder).

## 5. Knowledge graph

| Lớp | Node | Quan hệ |
|---|---|---|
| deterministic | Page 110, Section 11, Symbol 266, Object 11 | MENTIONS 434, LINKS_TO 347, MEMBER_OF 256, IN_SECTION 110, NEXT 95 |
| llm (730 triple) | Feature 273, Option 113, Value 103, Component 78, Method 47, Library 33, Event 22, Mode 20 | CONFIGURED_BY 257, PART_OF 143, REQUIRES 130, DEFAULT_IS 92, ALTERNATIVE_TO 46, IGNORES 33, INCOMPATIBLE_WITH 20, REPLACED_BY 9 |
| derived | – | MENTIONED_IN 1 102, RELATED 506 (156 khi `--no-llm`) |
| **Tổng** | **1 087 node** | **3 580 cạnh** · index: 110 lời gọi strong, 1,16 USD |

- Tỉ lệ triple bị loại: sai ontology **0 %**, sai evidence **0 %**. 8 trang có 0 triple, gồm `about-deprecation-process` (gold của q18).
- 3 triple hữu ích nhất: `map mode -[INCOMPATIBLE_WITH]-> opening combos` (trả lời q09); `bind -[REPLACED_BY]-> on` (migration API); `closed groups -[REPLACED_BY]-> lens` (trả lời q13).
- 1 triple sai lọt lưới: `unavailable fonts -[REPLACED_BY]-> sans-serif` — REPLACED_BY nghĩa là "bị gỡ/deprecated và được thay", còn đây chỉ là font dự phòng. Nó lọt vì bộ lọc chỉ kiểm tên quan hệ và câu trích có thật trong trang, không kiểm câu trích có chứng minh quan hệ (181/730 triple có evidence không nêu rõ head lẫn tail). Tỉ lệ loại 0 % không có nghĩa là chính xác 100 %.

## 6. GraphRAG

- **q11:** subgraph 128 node / 270 cạnh / 41 trang, chứa đủ 3/3 trang gold; flat top-6 cũng có 3/3. Cả hai vẫn trả lời "requires PDFKit" (0,5), do **hai** nguyên nhân: (1) ontology không diễn đạt được "không cần gì", nên graph chỉ có `PDF export -[REQUIRES]-> PDFKit`; (2) passage của `pdf-export` là chunk "Introduction" thay vì "Dependencies", vì câu hỏi không có từ chung với "None… built into…".
- **Bỏ hub cut-off:** 247 node / 520 cạnh / 84 trang (≈ 2×), context và câu trả lời không đổi — cut-off giảm một nửa subgraph mà không mất thông tin (mới đo trên 1 câu). Hai điều chỉnh sau khi đo: bỏ seed có nhãn trên > 30 % số trang ("nexus": q01 từ 208 còn 63 node); xếp trang bằng RRF(số fact, BM25) để trang hub `graph-nexus` không đẩy trang gold của q11 ra ngoài.

## 7. Benchmark

| system | accuracy | gold-page recall | latency (s) | LLM calls | tokens in / out | cost / q (USD) | errors |
|---|---|---|---|---|---|---|---|
| closed_book | 12% | 0% | 9.70 | 1.0 | 51 / 411 | 0.0042 | 0 |
| flat | 86% | 93% | 3.41 | 1.0 | 999 / 65 | 0.0027 | 0 |
| agentic | 86% | 92% | 6.07 | 2.4 | 2196 / 212 | 0.0026 | 0 |
| wiki | 72% | 90% | 3.27 | 1.0 | 1658 / 75 | 0.0041 | 0 |
| graph | 84% | 94% | 4.20 | 1.0 | 2526 / 69 | 0.0057 | 0 |
| hybrid | 86% | 98% | 3.14 | 1.0 | 2583 / 62 | 0.0058 | 0 |

Bootstrap 95 % CI (1 000 lần): hybrid − flat 0 pp [−8, +10]; graph − flat −2 [−12, +8]; agentic − flat 0 [−6, +6]; wiki − flat −14 [−32, +4]; flat − closed_book +74 [+62, +86].

1. **Mỗi hệ thống có điểm mạnh riêng ở loại câu khó.** Flat/agentic thắng single_hop (96 %; wiki 69 %, q03 trả lời "does not cover"); agentic thắng aggregation (q07: 1,0 so với 0,5); wiki thắng conflict (q11); wiki/graph/hybrid thắng unanswerable (q25 Svelte: flat/agentic đưa lệnh `npm install`). **Dự đoán ở mục 0.3 của tôi sai:** flat đạt 83 % ở cross_component, bằng graph/hybrid, vì câu hỏi nêu tên cả hai thành phần và q10 chỉ cần một trang (`features-3d-view`: "Map mode is always 2D"). Flat thực sự thua ở conflict và unanswerable — nhưng hai loại này chỉ có 1–2 câu.
2. **Recall là điều kiện cần nhưng không đủ.** Nó giải thích khoảng cách với closed_book (0 % → 12 %), nhưng giữa các hệ thống có retrieval, recall 90–98 % còn accuracy 72–86 %. q11: bốn hệ thống có đủ 3/3 gold vẫn chỉ được 0,5. Wiki: recall 90 % (tính theo slug được trích) nhưng accuracy 72 % vì chi tiết mất khi nén.
3. **Hoà vốn:** N = chi phí index / (USD/câu flat − USD/câu hệ thống) = 0,42 / (0,0027 − 0,0041) cho wiki, 1,16 / (0,0027 − 0,0057) cho graph. Mẫu số âm (context dài hơn flat) nên **không bao giờ hoà vốn**; 1 000 câu: flat 2,70, wiki 4,52, graph 6,86 USD, chưa kể index lại khi tài liệu đổi. Về giá trị, wiki/graph đúng ở conflict/unanswerable, nhưng với n = 1–2 câu bằng chứng còn yếu.
4. **Kiểm tra tay 5 câu: đồng ý 3/5.** Đồng ý: q03/wiki (0), q12/flat (0,5), q25/flat (0). Không đồng ý: q14/agentic (judge 0,5, tôi 1 — câu có/không đã trả lời đủ) và q16/graph (judge 0,5, tôi 1 — phần "tài liệu mâu thuẫn về thứ tự" đúng với `features-aggregate-links` dòng 61 và 108). Judge **khắt khe hơn** người chấm vì chấm theo từng ý tham chiếu; nó từng trả chuỗi rỗng (agentic/q14) trước khi tôi thêm bước gọi lại. Judge cùng model còn có thể ưu tiên văn phong của chính nó (Panickssery et al. 2024) và câu dài (Zheng et al. 2023), cần một judge khác họ model để đo.

**Giới hạn:** 25 câu (conflict n = 1), chạy một lần, mọi CI so với flat đều chứa 0; judge cùng model với generator; giá placeholder (strong 2/10, fast 0,1/0,5 USD/1M token); corpus nhỏ, hư cấu (~120K token).

## 8. Khuyến nghị

Với một bộ tài liệu SDK thật của công ty, tôi sẽ chọn một **router** theo loại câu hỏi, vì mỗi hệ thống có điểm mạnh riêng ở loại câu khó: mặc định **flat** (86 %, 0,0027 USD và 3,4 s mỗi câu), **wiki** cho câu về dependency hoặc mâu thuẫn (q11), **agentic** cho câu cần gom nhiều mục (q07). Router phải trả thêm chi phí index wiki và một bước phân loại câu hỏi, nên chỉ đáng khi các câu về dependency hoặc mâu thuẫn đủ quan trọng. Cần kiểm chứng trên bộ câu hỏi lớn hơn trước khi triển khai, vì với 25 câu chưa có khác biệt nào có ý nghĩa thống kê.
