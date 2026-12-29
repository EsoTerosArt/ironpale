# Threat model

What could go wrong on purpose or by accident, what already stops it, and what does not. The reviewer checks every
change against this file: a change that weakens a listed defence, or opens a door that is not listed, is a finding.

Keep each line concrete: who, what they could do, what stops them today. "Hackers" is not a threat; "a user who can
upload a file name with `..` in it" is.

## What is worth protecting

- <for example: customers' payment details>
- <for example: the signing key>
- <for example: the production database>

## Who could cause harm

- <for example: an anonymous visitor>
- <for example: a signed-in user acting on another user's data>
- <for example: a coding agent working in this repository>

## Threats and defences

One row per threat. `Status` is `stopped` (a guard or test stops it), `caught` (it is noticed after the fact) or
`open` (nothing stops it yet).

| Threat | Stopped or caught by | Status |
|---|---|---|
| <an agent edits the deploy config> | <IronPale `human_only_paths`> | stopped |
| <a secret is committed> | <IronPale `secret_paths` and the return check> | caught |
| <...> | <nothing yet> | open |

## Known open doors

What is `open` above, why it is accepted for now, and what would close it.

- <threat>: <why it is accepted> -> <the fix, when it is worth it>
