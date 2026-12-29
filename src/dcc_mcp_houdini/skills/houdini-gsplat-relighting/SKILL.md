---
name: houdini-gsplat-relighting
description: >-
  Houdini 22 Gaussian Splat relighting skill - prepare GSplats with SideFX
  Labs, relight them in Solaris/Karma, and rasterize them in Copernicus. Use
  when an agent must relight a captured splat while retaining typed scene and
  parameter control. Not for training or importing a new Gaussian Splat.
license: MIT
compatibility: "dcc-mcp-core 0.22.2+, Houdini 22.0+, SideFX Labs GSplat nodes"
allowed-tools: Bash Read Write Edit
metadata:
  dcc-mcp:
    dcc: houdini
    layer: pipeline
    stage: pipeline
    tools: tools.yaml
    search-hint: >-
      Gaussian Splat GSplat relighting Labs normals delight albedo Solaris
      Karma shadow bias dome light Copernicus rasterize camera image refine
    tags: [houdini, gsplat, gaussian-splat, sidefx-labs, solaris, karma, copernicus]
    recall-context:
      app_type: houdini
      domain: rendering
      workflow_stage: pipeline
      task_category: mutate
---

# Gaussian Splat relighting

Use the typed tools in this package for the cross-context handoff:

1. Inspect the SOP output and confirm point attributes and provenance before
   changing it. The preflight recognizes Houdini-native GSplats and standard
   3DGS PLY exports (`f_dc*`, `rot*`, `scale*`, `opacity`, and `f_rest*`). A
   public reconstruction showcase requires splats trained from at least three
   views of the same subject with solved camera poses. It also requires
   a typed camera-pose source and validation state when the capture uses a
   calibrated or estimated turntable. Estimated turntable poses remain blocked
   from public showcase use until optimizer or reprojection validation passes.
   It requires complete subject coverage and held-out evaluation over at least eight views
   with PSNR >= 25, SSIM >= 0.8, and LPIPS <= 0.2. These are publication gates,
   not guarantees that anatomy or identity is correct. Anatomy fidelity is a
   separate mandatory public-showcase gate: all evaluated regions from the
   fixed 12-region checklist must pass, silhouette IoU must be >= 0.90,
   normalized landmark error <= 0.03, thin-structure recall >= 0.85, and at
   least three novel views must be evaluated.
2. Prepare it with Houdini `Bake GSplats` when normalization is required, then
   Labs `Normals from GSplats` and/or `Delight GSplats`. Keep spherical
   harmonics enabled when the source provides `f_rest*` coefficients.
3. In Solaris, use `Relight GSplats` with USD lights, a render camera, shadows,
   shadow bias, and optional dome/HDRI lighting. Use `houdini-parameters` for
   version-specific Labs parameters that are not exposed by the setup tool.
4. In Copernicus, import the prepared or relit SOP result and use `Rasterize
   GSplats` with camera metadata. The setup tool can append Sharpen, HSV,
   Gamma, and Premult nodes and set the H22 network resolution; use parameter
   skills for further interactive tuning.

The expected handoff attributes are `P`, `Cd` or `albedo`, `N`, `orient`,
`scale`/`pscale`, opacity, and optional `GS_SPH_R/G/B` plus `ao`. The setup
tools resolve Labs node type aliases at runtime because Labs asset namespaces
vary between Houdini 22 builds.

Procedural meshes sampled into points are synthetic point clouds, not captured
Gaussian Splat reconstructions. They may test relighting mechanics, but must not
be presented as reconstruction evidence or public GSplat showcase input.

The fixed anatomy checklist covers the head capsule, compound eyes, antennae,
mouthparts, thorax, abdomen, forewings, hindwings, forelegs, middle legs, and
hind legs, plus tarsi/claws as an independent region across all six legs.
`anatomy_region_count` may include additional documented regions,
but `anatomy_regions_passed` must equal the total evaluated count. The bounded
public inputs accept at most 64 regions and 64 novel views; normalized metrics
must be finite values in [0, 1].

## Parameter application: `unsupported_parameters` is a real list

This package applies parameter overrides with `_set_first`, which probes each
requested name against the node and only records it as applied when a parameter
actually accepted the value. Names the node does not expose land in
`unsupported_parameters`.

**Do not "clean up" `unsupported_parameters`.** It is populated, not a constant
empty list. The dead-field pattern to remove elsewhere is different: a tool is
only dead when it routes overrides through a helper such as `set_parameters`,
which returns an empty second list unconditionally while the underlying
`parameter_edit` fails the call. `houdini-lookdev` reports the same genuine
second list as `errors`. Neither package may be swept into a dead-field removal.

## Trained checkpoint and subject-cleanup contract

When the source is a trained Nerfstudio `splatfacto` checkpoint, preserve the
actual Gaussian tensors: `means`, `scales`, `quats`, `opacities`,
`features_dc`, and `features_rest`. Export SH-rest coefficients in the Inria
PLY order (channel-major after transposing coefficient/channel axes), and keep
the training step plus checkpoint digest in the reconstruction manifest. A
dense or high-polygon proxy is not equivalent evidence.

Specimen and turntable captures commonly fit black-background Gaussians around
the subject. Cleanup must be deterministic and disclosed. Prefer this bounded
sequence:

1. fit and remove known capture fixtures such as a specimen pin;
2. derive a robust subject support volume from non-background Gaussians;
3. retain dark anatomy only when it is spatially supported by nearby subject
   Gaussians;
4. reject oversized dark splats outside the expected anatomical scale;
5. record source/kept/removed counts and cleanup thresholds.

Fixture cleanup is not accepted from a distant beauty frame alone. Validate
the cleaned splat from at least two source-camera projections and one novel
view, and explicitly inspect the fitted fixture region for coherent residual
clusters. Colored rings, labels, mounting wire, or pin fragments that remain
spatially disconnected from anatomy are a failed cleanup, even when the
overall silhouette is recognizable. Keep the result as engineering evidence
until those residuals are removed; do not promote it to a public beauty asset.

Do not use a global luminance threshold as a downstream `bee_mask` or subject
mask. It removes black compound eyes, dark thorax regions, antennae, and legs,
and produces a bright hollow silhouette even when the trained splat is valid.
Validate dark-anatomy retention and background rejection separately.

The published reconstruction bundle must keep camera provenance, finite-array
checks, bounds, Gaussian counts, hashes, and fresh holdout metrics. Never reuse
PSNR/SSIM/LPIPS from a different checkpoint; mark those metrics pending until
the matching checkpoint is rendered and evaluated.

For animated splats, verify that deformation preserves `orient`, anisotropic
`scale`, opacity, and SH attributes in addition to `P`. A point-position-only
deformation can appear plausible in a point preview while producing incorrect
ellipsoid orientation in a real GSplat rasterizer.
