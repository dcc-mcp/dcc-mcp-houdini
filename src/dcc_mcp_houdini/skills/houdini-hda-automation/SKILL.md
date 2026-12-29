---
name: houdini-hda-automation
description: >-
  Pipeline skill — HDA library automation and PDG/ROP execution: scan loaded
  HDA libraries, inspect definitions (inputs, parm templates, sections,
  version), instantiate digital assets with inputs/parameters, validate cooked
  nodes, cook TOP/PDG networks, and execute ROP output-driver chains. Pair with
  houdini-hda for install/save and houdini-render for single-ROP captures.
license: MIT
compatibility: "dcc-mcp-houdini 0.1+, Houdini 20.5+, dcc-mcp-core 0.22.2+"
allowed-tools: Bash Read Write Edit
metadata:
  dcc-mcp:
    dcc: houdini
    layer: domain
    stage: pipeline
    version: "1.1.0"
    tags: [houdini, hda, otl, digital-asset, pdg, top, rop, render, automation, validation, pipeline]
    search-hint: "hda otl digital asset definition instantiate validate cook pdg top tasks rop output driver render chain dependencies automation"
    tools: tools.yaml
    recall-context:
      app_type: houdini
      domain: assets
      workflow_stage: pipeline
      task_category: automate
---

# houdini-hda-automation

Typed automation tools for Houdini Digital Assets (HDA/OTL) and procedural
batch execution via PDG/TOP networks and ROP output-driver chains. Complements
`houdini-hda` (which installs/lists/executes/saves HDAs) with library scanning,
definition introspection, instantiation, validation, and graph-level cooking.

## Tool groups

- **`hda-query`** (read-only): `scan_hda_libraries`, `inspect_hda_definition`,
  `validate_hda`.
- **`hda-edit`:** `instantiate_hda` (async — creates and cooks a node) and
  `remove_hda_definition` (destructive — permanently deletes a single
  definition from its library file on disk; fails closed on live or
  indeterminable instance counts unless `allow_orphan_instances` is set, and
  supports `dry_run` that never installs a library or switches the active
  definition).
- **`pdg-rop`:** async `cook_top_network` and self-managed
  `execute_rop_chain`.

## Context limitations

- **Destructive definition removal:** `remove_hda_definition` calls
  `HDADefinition.destroy`, which rewrites the library file on disk (or the
  current HIP for embedded definitions) and cannot be undone. It fails closed:
  removal is refused when live instances exist, and also when the instance
  count cannot be reliably enumerated (reported as `instances_unknown`); only
  `allow_orphan_instances=true` overrides both. When the target library is not
  already loaded, a real removal installs it first so `destroy` rewrites that
  exact file; if the removal is then refused or fails, that install is rolled
  back (a library already loaded before the call is left untouched), so a
  refused removal never leaves a newly installed library loaded. It is not the
  same as unloading a library from the session — for that reversible,
  session-only operation use `houdini-hda`'s `uninstall_hda_file`. Always
  consider `dry_run=true` first when the target library is shared; a dry run
  never calls `destroy`, and with `hda_file` it neither installs the library nor
  switches the active definition. A dry run targeting a library that is not
  already loaded reports `Definition not found` rather than installing it.
- **Headless / no license:** all tools degrade through structured
  `skill_error` envelopes when `hou` is unavailable; PDG/ROP cooking still
  requires a valid Houdini session.
- **Long runs:** `instantiate_hda`, `validate_hda`, and `cook_top_network` use
  core async jobs. `execute_rop_chain` uses synchronous dispatch metadata so it
  returns its adapter-owned isolated job identity directly; poll it through
  `houdini_render__get_render_job` instead of occupying the Houdini event loop.
- **PDG stats:** `cook_top_network` reports `work_item_count` on a best-effort
  basis via `getPDGGraphContext()`; it may be `null` when the context is
  unavailable.
- **ROP dependencies:** `execute_rop_chain` honours upstream ROP inputs by
  default in both foreground and isolated workers; pass `ignore_inputs=true`
  to render only the named driver. UI and headless Houdini default to isolated
  `hython`; pass `background=false` only for intentional foreground execution.
  Interactive isolated launch requires a saved, clean HIP and never auto-saves
  the GUI scene. Headless isolation requires an existing HIP and captures its
  current state in a job-owned temporary snapshot without saving the source
  scene. A chain can complete without a
  discoverable output path when it has no execution/cook errors;
  inspect `output_verification` to distinguish this from verified file output.

## Tracer-bullet flow

1. `scan_hda_libraries()` → find an installed library / node type
2. `inspect_hda_definition("labs::my_asset")` → discover inputs + parm names
3. `instantiate_hda("/obj", "labs::my_asset", parameters={...}, inputs=[...])`
4. `validate_hda("/obj/my_asset1")` → confirm a clean cook
5. `cook_top_network("/obj/topnet1/output")` or
   `execute_rop_chain("/out/mantra1", frame_range=[1, 24])`
