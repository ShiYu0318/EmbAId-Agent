# NCU answer replay

The silent 56-second recording shows three source-checked Chinese answers and
one false abstention from a 24-question local experiment. The renderer uses
the concatenated stream recorded by `tools/ncu_eval/pipeline.py`. The reveal
speed is for reading. It does not reconstruct token arrival times or record
the production dashboard. The graphic shows actual end-to-end latency,
reranking, generation and the residual time for all remaining work.

Use the corpus from [the NCU fixture](../ncu_eval/README.md), the pipeline
environment with local Ollama and BGE, installed Chrome, and a Traditional
Chinese font. The original recording used PingFang TC on macOS.

```sh
# From the repo root, with $data set to the BEIR directory and the pipeline
# environment active (including sentence-transformers).
PYTHONPATH=apps/api python tools/ncu_eval/pipeline.py "$data" \
  --rerank --min-score 0.3 --top-k 3 > "$data/answers.jsonl"
uv run --isolated --no-project --with playwright==1.66.0 --with imageio-ffmpeg==0.8.2 \
  python tools/ncu_demo/render.py "$data/answers.jsonl" "$data" "$data/demo.mp4"
```

Use an unused output path. The selected questions and answers are bound to
a SHA-256 digest. If output changes, review the new text against the raw
documents and check the confidence threshold and model settings before
updating the digest in the generator. The renderer also validates selected
citations, displayed excerpts (whitespace normalized and omissions marked),
and expected answer/abstention decisions. It renders offline and does not
send questions to a help desk.

In the recorded run the passage filter was 0.3 and the answer threshold
was 0.35. Twelve of the 24 questions cleared the answer threshold. This
measures coverage. Reading the three successful examples cannot establish
accuracy across the other generated answers.
