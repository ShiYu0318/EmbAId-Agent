# Evidence criticism

The local Qwen critic read retrieved pages and already generated answers. It blocked two manually labelled unsupported Llama answers and missed the unsupported Qwen answer. It retained every answer labelled good in this small fixture. The generation pipeline keeps this experiment disabled. See summary.json for costs and counts and score.py for fingerprint checks. The experiment uses the fixed campus snapshot predating PR 218.

Run run.py with the corpus JSONL and the Llama and Qwen answer files from the NCU pipeline. Run score.py with its JSON output and the same two answer files.
