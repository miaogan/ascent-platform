# Bundled runtime provenance

These JavaScript files are browser runtimes, not character or media assets.
They are recorded separately so a runtime license check is not mistaken for a
license to any model, texture, voice, or character loaded by that runtime.

| Runtime | Version or immutable anchor | Upstream |
| --- | --- | --- |
| Three.js core, module, and addons | r186; file SHA-256s are in asset-passports.json | https://github.com/mrdoob/three.js/tree/r186 |
| `@pixiv/three-vrm` | 3.5.5 | https://github.com/pixiv/three-vrm/tree/v3.5.5 |
| PixiJS | 7.4.2 | https://github.com/pixijs/pixijs/tree/v7.4.2 |
| Pixi Live2D display adapter | Minified file does not embed a release number; SHA-256 is the version anchor | https://github.com/guansss/pixi-live2d-display |

The upstream declarations in the bundled files and the shared MIT license text are
recorded as evidence in each runtime passport. The Live2D Cubism Core is not
included: it is proprietary software governed by Live2D Inc.'s SDK terms and must
remain outside the public repository.
