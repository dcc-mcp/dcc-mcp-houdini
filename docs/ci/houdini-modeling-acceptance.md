# Typed modeling acceptance

In a fresh licensed Houdini Python process, with this checkout installed:

```sh
hython .github/scripts/run_houdini_modeling_acceptance.py
```

The runner uses MCP calls while `serve_headless` pumps HOM on its owner thread.
It creates a uniquely named transient object, authors three fuselage sections,
lofts them, bevels a rim blockout, builds a four-blade radial array, assigns a
material and UVs, then reads back parameters, cook status, and a
`dcc-mcp/model-state@1` export. It checks the deterministic fixed-view plan
from `verify_reference_fit`, validates reference bounds and capture metadata,
rebuilds the delivery SOP, repeats the same verification contract, and deletes
the object. A failure is rethrown on the owner thread and exits nonzero.

Missing evidence is never reported as a pass: without captures the verification
returns `unknown`, and a failed cook preserves its failure state. Fixed-view
captures are supplied as bounded metadata (`view`, `width`, `height`, `target`,
and `hidden` / `blocked` / `blank` flags); the verifier does not inspect image
pixels or open arbitrary capture paths.

The final marker records typed-call and raw-scripting counts for this focused
fixture. It excludes loading and cleanup from the denominator. This is not a
replay or visual acceptance of the full Apache reference asset, hierarchy, and
renders.

On Houdini 22.0.368 / Core 0.22.2, the fixture completed with 25 typed authoring
and verification calls, zero raw scripting calls, 16 loft primitives, 56 beveled
points, 32 rotor points, 11 readback parameters, and `pass` reference-fit status
both before and after rebuild. The complete issue #266 reference evaluation
remains separate.
