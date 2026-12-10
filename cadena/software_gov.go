package settlement

// Registro de versiones de software votado por los nodos (decisión de Sebastián, 2026-12-04).
//
// Dos clases de software, con el mismo camino que la tesorería (propuesta firmada por un nodo con peso,
// votación de VotingEpochs épocas, quórum 1/2, 2/3 sí, 3 votantes, espera de TimelockEpochs):
//   - "motor": el motor de inferencia con que los nodos ejecutan los modelos (Ollama, llama.cpp…). La
//     huella es el sha256 del manifiesto canónico: binarios por plataforma con su sha256, de dónde se
//     bajan y cómo se arrancan (nint-nodo/nint_motor.py). Una versión aprobada se activa
//     EngineActivationEpochs épocas después de la espera, para que todos los nodos la bajen y la
//     prueben. Desde entonces una época solo vale si declara ese motor (o el anterior, durante
//     EngineGraceEpochs épocas, para las respuestas que llegan tarde).
//   - "app": la app del nodo (Mac, Windows…). La huella es el sha256 del fichero SHA256SUMS de la
//     versión. Queda registrada al acabar la espera: cualquiera puede comprobar en la cadena que la app
//     que bajó es una versión aprobada por los nodos, sin fiarse de la web de descargas.
// Los nodos proponen y votan solos (nint_motor.py): votan sí solo si la versión pasa su ensayo.

import (
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"sort"

	storetypes "cosmossdk.io/store/types"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

const (
	softwareDomain              = "NINT:SOFTWARE-PROPUESTA:1\x00"
	EngineActivationEpochs      = 24
	EngineGraceEpochs           = 1
	softwarePrefix         byte = 33
)

type softwareEntry struct {
	Kind    string `json:"software"`
	Version string `json:"version"`
	Hash    string `json:"hash"`
	From    uint64 `json:"from"`
	ID      string `json:"id,omitempty"`
}

func softwareProposalMessage(chainID string, p TreasuryProposal) []byte {
	return []byte(softwareDomain + chainID + "\x00" + p.ID + "\x00" + p.Software + "\x00" + p.SoftwareVersion +
		"\x00" + p.SoftwareHash + "\x00" + p.Memo)
}

func validSoftwareProposal(p TreasuryProposal) bool {
	if p.Software != "motor" && p.Software != "app" {
		return false
	}
	h, err := hex.DecodeString(p.SoftwareHash)
	return err == nil && len(h) == 32 && hex.EncodeToString(h) == p.SoftwareHash &&
		len(p.SoftwareVersion) > 0 && len(p.SoftwareVersion) <= 64 && p.Denom == "" && p.Generator == ""
}

// Clave {33} + clase + 0 + época de activación (8 bytes, big endian).
func softwareKey(kind string, from uint64) []byte {
	k := append([]byte{softwarePrefix}, []byte(kind)...)
	k = append(k, 0)
	return binary.BigEndian.AppendUint64(k, from)
}

func registerSoftware(ctx sdk.Context, store storetypes.KVStore, epoch uint64, p proposalState) uint64 {
	from := epoch
	if p.Soft == "motor" {
		from = epoch + EngineActivationEpochs
	}
	raw, _ := json.Marshal(softwareEntry{Kind: p.Soft, Version: p.SoftVer, Hash: p.SoftHash, From: from})
	store.Set(softwareKey(p.Soft, from), raw)
	return from
}

// softwareEntries: las versiones registradas de una clase, por época de activación.
func softwareEntries(raw map[string][]byte, kind string) []softwareEntry {
	pre := string(append(append([]byte{softwarePrefix}, []byte(kind)...), 0))
	var keys []string
	for k := range raw {
		if len(k) == len(pre)+8 && k[:len(pre)] == pre {
			keys = append(keys, k)
		}
	}
	sort.Strings(keys)
	var out []softwareEntry
	for _, k := range keys {
		var s softwareEntry
		if json.Unmarshal(raw[k], &s) == nil {
			out = append(out, s)
		}
	}
	return out
}

func (e Engine) softwareRaw(ctx sdk.Context) map[string][]byte {
	raw := map[string][]byte{}
	it := storetypes.KVStorePrefixIterator(ctx.KVStore(e.Store), []byte{softwarePrefix})
	defer it.Close()
	for ; it.Valid(); it.Next() {
		raw[string(it.Key())] = it.Value()
	}
	return raw
}

// EngineFromRaw: el motor activo en la época y los que aún valen por la gracia (el anterior durante
// EngineGraceEpochs). Sin registro: el del génesis (vacío = sin comprobar).
func EngineFromRaw(raw map[string][]byte, epoch uint64) (active softwareEntry, valid []softwareEntry) {
	var p GenesisPolicy
	_ = json.Unmarshal(raw[string([]byte{7})], &p)
	active = softwareEntry{Kind: "motor", Version: p.EngineVersion, Hash: p.EngineHash}
	prev := active
	for _, s := range softwareEntries(raw, "motor") {
		if s.From > epoch {
			continue
		}
		prev, active = active, s
	}
	valid = []softwareEntry{active}
	if active.From > 0 && epoch < active.From+EngineGraceEpochs && prev.Hash != "" {
		valid = append(valid, prev)
	}
	return active, valid
}

var errWrongEngine = errors.New("epoch uses an inference engine that is not the active one")

func (e Engine) checkEngine(ctx sdk.Context, epoch uint64, version, hash string) error {
	raw := e.softwareRaw(ctx)
	if pol, _ := json.Marshal(e.policy(ctx)); pol != nil {
		raw[string([]byte{7})] = pol
	}
	active, valid := EngineFromRaw(raw, epoch)
	if active.Hash == "" {
		return nil // red sin motor registrado: no se comprueba
	}
	for _, v := range valid {
		if v.Version == version && v.Hash == hash {
			return nil
		}
	}
	return errWrongEngine
}

// SoftwareFromRaw: para `nintred software`: motor activo en la época, motores válidos y todas las
// versiones aprobadas de la app.
func SoftwareFromRaw(raw map[string][]byte, epoch uint64) map[string]any {
	active, valid := EngineFromRaw(raw, epoch)
	return map[string]any{"epoca": epoch, "motor": active, "motores_validos": valid,
		"motores": softwareEntries(raw, "motor"), "app": softwareEntries(raw, "app")}
}
