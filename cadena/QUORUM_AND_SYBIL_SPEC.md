# Especificación de endurecimiento anti-Sybil y quórum para `outputs/nint-cosmos/`

*(Documento de diseño listo para portar a Go en cuanto `go` esté disponible en el entorno de ejecución, manteniendo sin cambios los `.go` actualmente verificados.)*

El prototipo ejecutable de estas reglas está validado en Python en [nint_sybil_quorum.py](../nint-testnet/nint_sybil_quorum.py) y [test_sybil_quorum.py](../nint-testnet/test_sybil_quorum.py).

## 1. De coordinador único a quórum *k*-de-*n* (`settlement.go`)
- **Estado actual (`settlement.go:34-60`):** `Engine.Coordinator ed25519.PublicKey` verifica una sola firma sobre `"NINT:CHECKPOINT:1\x00" + packet.Checkpoint`.
- **Cambio propuesto:**
  - Reemplazar o ampliar `Engine.Coordinator` con `Committee []ed25519.PublicKey` y `QuorumThreshold int` (`1 <= QuorumThreshold <= len(Committee)`).
  - Ampliar `CertifiedExport` con `Signatures []CertifierSig` (`{Signer string, Signature string}`), manteniendo compatibilidad con `Signature` única solo si `QuorumThreshold == 1` y `len(Committee) == 1`.
  - Verificar en `Engine.Apply`: cada `Signer` pertenece a `Committee`, no hay duplicados en el mismo paquete, `ed25519.Verify` pasa para el mensaje `"NINT:CHECKPOINT:1\x00" + packet.Checkpoint`, y `len(valid) >= QuorumThreshold`.

## 2. Límites anti-Sybil en referidos (`referrals.go`)
- **Estado actual (`referrals.go:19-55`):** `RegisterReferral` permite que cualquier cuenta sea invitadora sin madurez previa y `splitReward` recorre toda la cadena sin límite de profundidad.
- **Cambio propuesto:**
  - Añadir prefijo de estado `5` (o contador de épocas liquidadas por cuenta) y exigir `completedEpochs(inviter) >= MinInviterEpochs` antes de aceptar `RegisterReferral`.
  - Limitar `splitReward` a `MaxReferralDepth` saltos (p. ej. `3`), conservando exactamente los `unint` totales y el acarreo en vigésimos (`referralDenominator = 20`).
  - **Actualización 2026-12-03 (decisión de Sebastián, emisión v0.7.4 regla 15): sin límite de niveles.** `MaxReferralDepth` queda vacío (nil) en la política; la tesorería (`treasury_bps`, 7 %) se descuenta antes de los referidos y salda primero la deuda del fondo puente (`bridge_debt_unint`) sin acuñarla. Ver `treasury_test.go`.
  - **Actualización 2026-12-07 (decisión de Sebastián): dos niveles como máximo.** En la política de la red definitiva `max_referral_depth: 2` (invitado → quien invitó → quien invitó a este, y ahí termina). El código ya lo soporta: `splitReward` corta en `depth >= MaxReferralDepth`.

## 3. Vínculo de operador y fianza en auditores (`auditor_binding.go` / `settlement.go`)
- **Estado actual (`auditor_binding.go:17-33`):** `BindAuditor` vincula una clave Ed25519 a una cuenta Cosmos siempre que exista previamente en `e.Accounts`.
- **Cambio propuesto:**
  - Registrar el `operator_id` / fianza mínima en el alta de auditores y verificar en la capa de época (`nint_sybil_quorum.py`) que ningún par en `audit_pairs` comparta `operator_id`, además de asignar un tercer nodo `tie_breaker` cuando el par discrepa.

## 4. Decisión explícita sobre créditos Python históricos vs Cosmos
- Dejar documentado en génesis de red si los créditos Python previos a Cosmos (`evidencia/nint-phone-bundle.json`, épocas 1..15+) se consideran **solo registro histórico** (arranque limpio con saldo 0 en mainnet) o si se importan como snapshot congelado en `InitChain`, evitando mezclar ambas historias contables.
  - **Decidido (2026-12-11):** arranque con saldo 0 para todos, sin premine; de la primera etapa pasan solo el número de fundador y las relaciones de invitación.

## Actualización 2026-12-07: Verificación v0.4.3

Decisión de Sebastian: quórum de 3 nodos por clase de hardware (`min_clase` en red.json), verificador asignado por el faro (solo su veredicto decide: su ACEPTADA vale y su RECHAZADA es falta; la RECHAZADA de un nodo al que no le tocó no multa ni retiene, y quien la firmó puede pedir escalada al comité con fianza; cada 24 épocas sin veredicto pasa al siguiente), retención de todo el pago de un nodo mientras tenga respuestas de la muestra pendientes, y multa 29× (antes 21×). Implementado en nint-nodo/nint_sorteo.py y nint_epoca.py (retencion.json, `retencion_sha256` en el manifiesto); la cadena aplica credits y fines sin cambios.
