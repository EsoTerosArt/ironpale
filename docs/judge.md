# The Judge

Optional, and off until you choose a model for it. A key lying around on your machine does not switch it on. **This is the only part of IronPale that uses the network.** In the examples `hook.py` is short for `python path/to/ironpale/ironpale/hook.py`.

A typed second opinion from a model you choose. It runs the receipt check first, then asks three typed questions: does the
evidence support the claim and the action (a probability), what is the single biggest weakness (one choice), and how
much harm if the claim is wrong (0 to 3).

```
hook.py judge --claim "..." --evidence "..." --action "..." [--report review.md] [--ticket PAY-12]
hook.py ask --type choice --text "..." --question "..." --option A --option B
```

- It is a signal for a human or a reviewer, never a verdict.
- **Calibration.** A model's scale can be harsh (with one we tried, sound claims scored around 0.3), so a raw number is hard to read.
  `hook.py calibrate --builtin` scores 40 known-answer cases and derives two thresholds; from then on every score
  comes with a band: `weak`, `unclear` (a human or the reviewer decides) or `strong`. A `strong` band is downgraded
  to "strong with a weakness" when the Judge names a gap, and says "a human decides" when the harm if wrong is high.
  Every claim scored for a ticket that a human later accepts or rejects becomes a labelled case of your own, and
  `hook.py calibrate` folds those in. Thresholds are per model and dropped when the model changes.
- When the reviewer returns `verified` and the Judge rates its evidence `weak`, nobody is overruled, but the
  coordinator is told before the ticket ships.
- The key comes from an environment variable with its name, such as `OPENAI_API_KEY`, or from the file named by `judge.key_file` in
  `~/.ironpale/config.json`, or from `~/.ironpale/keys.env`. It is never printed or logged.
- A repository cannot change the endpoint, the model or the key location; a cloned repo must not be able to redirect
  your claims or your key. `validate` says so when a repository's config tries.
- **Choosing the model.** Two commands, run by you (an agent is refused both); nothing is sent while setting up:

  ```
  hook.py judge-backend --use openai       # or: anthropic, gemini, custom
  hook.py key --set OPENAI_API_KEY         # asks for the key and does not show it
  hook.py judge-backend                    # shows what is in use and whether its key is found
  ```

  | `--use`     | asked at                                   | default model     | key name            |
  |-------------|--------------------------------------------|-------------------|---------------------|
  | `anthropic` | `api.anthropic.com/v1/messages`            | `claude-opus-5-5` | `ANTHROPIC_API_KEY` |
  | `openai`    | `api.openai.com/v1/chat/completions`       | `gpt-5.5`         | `OPENAI_API_KEY`    |
  | `gemini`    | `generativelanguage.googleapis.com` (generateContent) | `gemini-2.5-flash` | `GEMINI_API_KEY` |
  | `custom`    | your own server                            | you name it       | you name it         |

  `--model`, `--endpoint`, `--key-name` and (Anthropic) `--effort` change one setting; `--reset` switches the Judge
  off again. The model gets the three questions in a fixed prompt that treats your text as data, must answer in JSON,
  and every answer is checked (a probability between 0 and 1, one of the listed weaknesses, a harm level in range)
  before it is used; anything else is "not connected (UNREADABLE_REPLY)", never a guess. A refusal is reported, not
  retried. With Anthropic's own models a refusal is retried once on a fallback model, server side
  (`fallbacks: "default"`).
- **Your own server** gets one POST and answers with JSON. Set it in `~/.ironpale/config.json`, never in a repository:

  ```
  {"judge": {"provider": "custom", "endpoint": "http://127.0.0.1:8080/ask", "model": "mine"}}

  request   {"model": "mine", "state": {"claim": "...", "evidence": "...", "action": "..."},
             "questions": {"support": {"type": "yesno", "instructions": "..."},
                           "weakness": {"type": "choice", "instructions": "...", "criteria": {"none": "...", ...}},
                           "harm": {"type": "score", "instructions": "...", "criteria": ["...", ...]}}}
  reply     {"model": "mine", "answers": {"support": {"yesno": 0.7}, "weakness": {"choice": "none"},
                                          "harm": {"score": 1}}}
  ```

- **Where a key may go.** Each provider's key goes only to that provider's host. Another endpoint must be https unless
  it is this machine, must name its own key (`judge.key_env`; a server on this machine may need none) and must name its
  model. A setting that breaks one of these is not saved, and stops the Judge with the reason if it was written by hand.
  `status` shows the host in use.
- Another server is another model, even under the same name. Its scores are not comparable, so bands are kept per
  endpoint and model: after a change there are none until `calibrate --builtin` has been run against the new one.
- A leak gate runs before the network: source code, keys, tokens, passwords and private keys are refused, as is
  anything matching the project's `judge.forbidden_regex`.
- If the Judge cannot be reached, the result says "not connected" with the reason. A score is never invented, and an
  outage does not block work.

State lives in `<git common dir>/ironpale/` (event log, hook trace) and in each worktree's git dir
(spin and return counters). Nothing is written to tracked files.

---
[Back to the README](../README.md)
