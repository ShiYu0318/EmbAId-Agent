# Does the source id lead to the right passage?

Small models often state the right fact and name the wrong passage. `src/rag/support.py` compares
each id with its sentence and corrects it when the passages leave no doubt. This measures how often
ids are wrong and what the check changes.

`fixture.json` holds six passages of a fictional hiking club, written for this test, and 26 questions
in Chinese and English whose answer is in exactly one of them. Each model got all six passages with
the right one at rank 1, 2 or 3. Only replies with the right answer are counted; a reply counts as right
when it cites that passage and no other.

| Model | Rank of the right passage | Right as written | Right after the check |
| --- | ---: | ---: | ---: |
| llama3 (8B) | 1 | 22 / 24 | 24 / 24 |
| llama3 (8B) | 2 | 20 / 25 | 23 / 25 |
| llama3 (8B) | 3 | 18 / 26 | 25 / 26 |
| qwen3.5:4b | 1 | 26 / 26 | 26 / 26 |
| qwen3.5:4b | 2 | 24 / 25 | 25 / 25 |
| qwen3.5:4b | 3 | 25 / 25 | 25 / 25 |

The rules were set while looking at the first two rows; the other four were run afterwards. No right
id was changed to a wrong one.

What it does not do: an id stays as written when two passages hold the sentence about equally well,
when an English answer about Chinese pages has no figure to compare, or when the id comes before the
fact. The three ids still wrong are of these kinds. The fixture is small and has one author, and its
answers are short facts; a summary shares fewer words with its passage and is changed less often.

```sh
cd apps/api
PYTHONPATH=. .venv/bin/python ../../tools/citation_eval/run.py replies.jsonl ollama/llama3:latest 3
PYTHONPATH=. .venv/bin/python ../../tools/citation_eval/score.py replies.jsonl
```
