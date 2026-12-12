# NINT · Natural Intelligence

**A decentralized network for auditing artificial intelligence.**
Passive nodes on ordinary laptops test open AI models against seven red lines, check each other's work, and record every result in a public, signed chain.

- Website: https://nint.ch
- Whitepaper: https://nint.ch/whitepaper · DOI [10.5281/zenodo.25103640](https://doi.org/10.5281/zenodo.25103640) (v1.2)
- Windows app: [Microsoft Store](https://apps.microsoft.com/detail/9PLGFDGQWCTS)

> Open-source node, chain and tests for a public network that audits AI models. NINT is issued only for verified work; it is not sold and carries no promise of value.

## What is in this repository

| Folder | What it does |
|---|---|
| `nodo/` | The node: audit engine (Ollama / llama.cpp), hardware classes (CPU, Apple, NVIDIA, other GPUs via Vulkan), AI attacker and test generator, peer verification by a panel of 3, committee signer, epoch closing, emission rules (paid per verified test, no fixed number per node), lending memory to run large models split across nodes, desktop apps (Windows Store, macOS) and a self-updating Linux installer. |
| `cadena/` | The chain (Go, Cosmos SDK / CometBFT): settlement of signed epochs, starting deposits from a common fund, withdrawable own deposits, penalties, referrals (2 levels), treasury and software governance, IBC. |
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
# chain (go.mod pins the go1.24.4 toolchain; newer Go releases fail to build the sonic dependency)
cd cadena && GOTOOLCHAIN=go1.24.4 CGO_ENABLED=0 go test ./...
# node (needs: pip install cryptography)
cd nodo && python3 -m unittest -v test_emision test_sorteo test_generador test_generador_ia test_motor test_escalada test_presta test_voto_reclamo test_prestamo test_papel test_peticiones test_firmante
# first-run rules (folder piloto/)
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
