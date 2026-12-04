# Kokoro TTS provenance

Recorded for ERIS-13 on 2026-12-04. This is an engineering provenance record,
not legal advice or a warranty that no third party will assert a claim.

## Software

- Inference library: `kokoro==0.9.4`
- Repository: <https://github.com/hexgrad/kokoro>
- License: Apache-2.0
- PyPI wheel SHA-256:
  `a129dc6364a286bd6a92c396e9862459d3d3e45f2c15596ed5a94dcee5789efd`
- Chinese G2P: `misaki==0.9.4`
- Repository: <https://github.com/hexgrad/misaki>
- License: Apache-2.0
- PyPI wheel SHA-256:
  `90e2eeb169786c014c429e5058d2ea6bcd02d651f2a24450ba6c9ffc0f8da15a`

The upstream repository explicitly describes Kokoro as an open-weight model with
Apache-licensed weights:
<https://github.com/hexgrad/kokoro#readme>.

The repository carries the complete canonical Apache License 2.0 text from
<https://www.apache.org/licenses/LICENSE-2.0.txt> at
`third-party-licenses/Apache-2.0.txt`. `.gitattributes` enforces LF for the
license file. The passport records the checked-out LF digest,
`c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4`; the earlier
CRLF rendering had digest
`1eb85fc97224598dad1852b5d6483bbcf0aa8608790dcc657a5a2a761ae9c8c6`. Both contain
the same license text and differ only in line endings.

## Model

- Repository: <https://huggingface.co/hexgrad/Kokoro-82M-v1.1-zh>
- Release: v1.1-zh
- Published: 2025-02-26
- Model license: Apache-2.0
- Model SHA-256:
  `b1d8410fa44dfb5c15471fd6c4225ea6b4e9ac7fa03c98e8bea47a9928476e2b`
- Architecture: StyleTTS 2 + ISTFTNet, 82 million parameters

The model card says the Chinese data was freely and permissively granted by
LongMaoData and that the released model is Apache-2.0. The public repository
records the lock and hashes but does not vendor model weights or voice tensors.

## Voice

- Voice ID: `zf_001`
- Package: `voices/zf_001.pt`
- Voice package SHA-256:
  `9bdc9a87e13e9bb1ea3e7803259c2ecbfebaeeb2ff80b5d0c76df1a464c1c962`
- Package license: Apache-2.0 as part of the model repository
- Identity claim: none. The public case does not claim that this is a named real
  person or an identity-matched clone.

The asset gate treats code, model checkpoint, and voice package as separate
records. A code license is not accepted as evidence for the weights, and a model
license alone is not used to silence an unknown-voice error at runtime.

## Runtime checks

`scripts/serve_kokoro.py` verifies both the checkpoint and selected `zf_001` voice
package SHA-256 before serving, reports CPU/CUDA capabilities, supports an
offline-only mode, and returns explicit error codes for missing models, hash
mismatches, unknown voices, invalid input, and timeouts.
`scripts/check_tts_env.py` performs a deeper dependency and synthesis probe.
