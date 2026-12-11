# NINT · Natural Intelligence

**A decentralized network for auditing artificial intelligence.**
Passive nodes on ordinary laptops test open AI models against seven red lines, check each other's work, and record every result in a public, signed chain.

- Website: https://nint.ch
- Whitepaper: https://nint.ch/whitepaper · DOI [10.5281/zenodo.24956687](https://doi.org/10.5281/zenodo.24956687)
- Windows app: [Microsoft Store](https://apps.microsoft.com/detail/9PLGFDGQWCTS)

> Open-source node, chain and tests for a public network that audits AI models. NINT is issued only for verified work; it is not sold and carries no promise of value.

## What is in this repository

| Folder | What it does |
|---|---|
| `nodo/` | The node: audit engine (Ollama / llama.cpp), AI attacker and test generator, peer verification, committee signer, epoch closing, emission rules, desktop apps (Windows Store, macOS). |
| `cadena/` | The chain (Go, Cosmos SDK / CometBFT): settlement of signed epochs, bridge loan fund, penalties, referrals (2 levels), treasury and software governance, IBC. |
| `piloto/` | The network's first run: coordinator, signed epochs, quorum and anti-Sybil rules, phone reviewer and independent verifier. |
| `reproducir/` | Reproducible inference: re-run a case and check tokens and logit hashes on another machine. |
| `evaluacion/` | Offline evaluation bench: generators, held-out families, adjudicator, tests. |
| `lora/` | Scripts to fine-tune the attacker model (LoRA) with what each audit learns. |
| `operacion/` | Backup, health check and recovery procedure for a server. |
| `especificaciones/` | Emission and verification specifications. |
| `original/` | The first Python prototype (VDF, question assignment). |
| `archivo/` | Superseded early documents, kept for history only. |
| `whitepaper/` | Whitepaper (PDF). |

Most comments and docs are in Spanish; the website and whitepaper are in English and Spanish.

## Running tests

```sh
# chain (Go 1.25+)
cd cadena && CGO_ENABLED=0 go test ./...
# node
cd nodo && python3 -m unittest -v test_emision test_sorteo test_generador test_motor test_escalada
# pilot rules
cd piloto && python3 -m unittest -v
```

Scripts that talk to a live server use the placeholder `SERVIDOR-NINT`; replace it with the address of the server you run. No keys, passwords or server credentials are included: each node creates its own keys on first start.

## Security

If you find a vulnerability, please write to genesis@nint.ch instead of opening a public issue.

## License

Apache License 2.0. See [LICENSE](LICENSE).

---

## En español

NINT es una red descentralizada para auditar inteligencia artificial. Nodos pasivos instalados en portátiles normales ponen a prueba modelos abiertos contra siete líneas rojas, revisan el trabajo de los demás y dejan cada resultado en una cadena pública y firmada. NINT solo se emite por trabajo verificado: no se vende y no promete ningún valor. Licencia Apache 2.0.
