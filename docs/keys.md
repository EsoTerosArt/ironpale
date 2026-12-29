# Keys

In the examples `hook.py` is short for `python path/to/ironpale/ironpale/hook.py`.

API keys for every project live in one place: `~/.ironpale/keys.env`, one `NAME=value` per line. Any service's key
can go there. Code reads one with `vault.get("NAME")`; an environment variable of the same name wins.

```
hook.py vault            # where keys are, their names (never values), whether the file is private
hook.py vault --secure   # restrict the folder and the key file to your user
hook.py key --set NAME   # store a key without showing it (then restricted to your user); --remove NAME, --list
```

What protects them:

- The folder and file are readable by your user only (`vault --secure`).
- The Judge sends each provider's key only to that provider's HTTPS host and refuses redirects, so a key cannot
  follow one elsewhere. The machine config that names the host cannot be written by an agent.
- No text containing a stored key value is sent to a model.
- A return whose changed files contain a stored key value is rejected, so an agent cannot commit a key.
- The key file cannot be opened through Read or Edit, by anyone; shell commands that name it are denied.
- Agents are also denied shell commands that name a project secret path (`.env`, `*.pem` ...).
- Commands run by the merge trial do not inherit key-like environment variables.
- `vault` warns when a key file sits inside a git repository, and loudly when it is tracked.

What does not: any program running as you can read the file, and the shell check reads the command text, it does not
sandbox the shell. If a key may have been exposed, rotate it.

---
[Back to the README](../README.md)
