#!/bin/bash
# Dos cadenas NINT locales: A (nuestra red) y B (hace de Kava, con "uusdt" en el génesis del laboratorio).
set -e
B=/private/tmp/claude-501/s/193862744407/scratchpad/ibc-e2e
RLY="$B/../gobin/relayer --home $B/rly"
COM=1111111111111111111111111111111111111111111111111111111111111111
rm -rf $B/a $B/b $B/rly
$RLY config init >/dev/null
for c in a b; do
cat > $B/chain-$c.json <<J
{"type":"cosmos","value":{"key":"relayer","chain-id":"nint-$c-1","rpc-addr":"http://127.0.0.1:2775$([ $c = a ] && echo 1 || echo 2)","account-prefix":"cosmos","keyring-backend":"test","gas-adjustment":1.5,"gas-prices":"0unint","debug":false,"timeout":"20s","output-format":"json","sign-mode":"direct"}}
J
$RLY chains add --file $B/chain-$c.json nint-$c >/dev/null
$RLY keys add nint-$c relayer >/dev/null
done
$RLY keys add nint-b lab >/dev/null
RA=$($RLY keys show nint-a relayer); RB=$($RLY keys show nint-b relayer); LAB=$($RLY keys show nint-b lab)
echo "{\"chain_id\":\"nint-a-1\",\"network\":\"nint-a\",\"committee\":[\"$COM\"],\"threshold\":1,\"nodes\":{},\"policy\":{\"payment_denoms\":[]},\"test_balances\":{\"$RA\":\"1unint\"}}" > $B/red-a.json
echo "{\"chain_id\":\"nint-b-1\",\"network\":\"nint-b\",\"committee\":[\"$COM\"],\"threshold\":1,\"nodes\":{},\"test_balances\":{\"$RB\":\"1unint\",\"$LAB\":\"500000000uusdt\"}}" > $B/red-b.json
echo "relayer A $RA / relayer B $RB / lab $LAB"
