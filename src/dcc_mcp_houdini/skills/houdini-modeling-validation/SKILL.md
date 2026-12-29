---
name: houdini-modeling-validation
description: >-
  Export bounded Houdini SOP modeling state, read back parameters and cook status
  after modeling mutations, and verify repeatable fixed-view reference-fit
  evidence. Use it for cross-DCC modeling verification with explicit unavailable
  checks.
license: MIT
compatibility: "dcc-mcp-houdini 0.1+, Houdini 20.5+, dcc-mcp-core 0.22.2+"
allowed-tools: Bash Read Write Edit
metadata:
  dcc-mcp:
    dcc: houdini
    layer: domain
    stage: validation
    version: "1.1.0"
    tags: [houdini, modeling, validation, model-state, topology, uv, materials, reference-fit, readback]
    search-hint: "Houdini modeling state validation topology UV materials bounds hierarchy model-state reference fit cook readback fixed view"
    search-aliases: [modeling validation, geometry acceptance, mesh readback, cross-DCC modeling, reference fit, cook status]
    tools: tools.yaml
    recall-context:
      app_type: houdini
      domain: verification
      workflow_stage: validation
      task_category: verify
---

# houdini-modeling-validation

Export a bounded `dcc-mcp/model-state@1` payload from one cooked SOP node. The
payload separates observed geometry from unavailable host evidence so the core
verification skill can return `pass`, `fail`, or `unknown` without inferring
success from a cook response.

## Workflow

1. Run a typed operation from `houdini-mesh-ops` or `houdini-geometry`.
2. Call `readback_model_mutation` on the resulting SOP node to read parameters,
   cook status, and `dcc-mcp/model-state@1` evidence. A failed cook is preserved
   in `cook_status` and returned as `partial: true` without a state verdict.
3. Pass the returned `state` to the core `validate_scene_vs_spec` tool, or call
   `verify_reference_fit` to combine the spec verdict with reference bounds and
   fixed-view captures.
4. Repeat the same `plan` (front / side / top / three-quarter at the fixed
   resolution) after a rebuild and pass the resulting capture records to
   `verify_reference_fit`. Treat `unknown` and `unavailable` as missing evidence
   and retain the payload when a check fails.

Houdini SOPs expose geometry facts directly. Object Euler readback and a
portable manifold test are reported as unavailable when the current host does
not provide them through HOM. Captures are supplied as metadata by the caller
(`view`, `width`, `height`, `target`, and `hidden` / `blocked` / `blank` flags);
the verifier never reads image pixels or authorizes arbitrary paths.
