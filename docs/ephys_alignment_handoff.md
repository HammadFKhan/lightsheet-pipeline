# Handoff: from the stitched brain to the ephys alignment GUI

For the agent that will set up electrode localization. Written 2026-12-02. Nothing on the alignment side has been installed,
converted or run yet.

## Target software
- Local clone: `Documents\GitHub\ibl-ephys-alignment-gui` (next to this repo). It is the AIND fork
  (`AllenNeuralDynamics/ibl-ephys-alignment-gui`, upstream `int-brain-lab/iblapps`), v0.5.0, PyQt6, Python >= 3.10.
  Start with its `AGENTS.md`, `README.md` and `docs/input_datapackage_contract.md`.
- On 12-02 `uv` was not on PATH and the default `python` was 3.8, so it needs its own environment.

## What the GUI loads (read from its code and schema 4.1.0)
It does **not** open a stitched TIFF or Zarr directly. It opens a mouse folder with a `datapackage.json` that references:

| Part | Contents |
|---|---|
| `transforms` | Four ANTs files: image -> template affine and warp, template -> CCF affine and warp |
| `histology.image_space` | `registration` (the sample volume), `ccf_template` and `labels` brought into image space (read with SimpleITK), and `registration_pipeline_geometry`, a JSON sidecar (`anatomical-header/1`, LPS, millimetres) whose size must match the template volume |
| `probes[recording][ephys_collection]` | `probe_id`, `num_shanks`, `xyz_picks`, `ephys` folder, optional channel table |
| `xyz_picks` JSON | `{"xyz_picks": [[x, y, z], ...]}` in micrometres, RAS, in the sample's own (not template-rotated) image space |
| `ephys` folder | IBL ALF files (spikes, clusters, `channels.localCoordinates.npy`, `rawInd`, `shankInd`, RMS/PSD; `band_corr/`) |

## How AIND builds that package
`AllenNeuralDynamics/aind-ibl-ephys-alignment-preprocessing`. Summary from a web read of its README and docs on 12-02
(`manifest_reference.md`, `building_a_manifest.md` and `ephys_inventory.md` were not read): re-check before relying on it.
- Histology input is laid out for SmartSPIM: `image_tile_fusing/OMEZarr/<channel>.zarr` and an existing ANTs registration under
  `image_atlas_alignment/<channel>/` (`ls_to_template_SyN_0GenericAffine.mat`, `..._1InverseWarp.nii.gz`, plus a transform
  geometry JSON), then template -> CCF transforms and 25 um template, annotation and label files. It **uses** registrations; it
  does not create them. Other templates can be supplied through override transforms. Other microscopes are not addressed.
- Probe tracks: Neuroglancer point annotations (JSON), one named layer per track.
- Manifest CSV (name containing `manifest`): `mouseid`, `sorted_recording`, `probe_file`, `histology_track_id`,
  `ephys_collection`; `histology_shank` for multi-shank probes.
- Ephys: sorted output **and** raw recordings; conversion by `aind-ephys-ibl-gui-conversion`.
- Run on Code Ocean or locally with `uv` (`aind-ibl-preprocess`). Windows support is not stated.

## What exists locally
- Stitched volume (HFK004): `D:\Ephys\WT\lightsheet\HFK004\refined_raw_work\fused\full.zarr`, one Zarr v2 array per pyramid level,
  axes c, z, y, x = 2, 1120, 6221, 5125; voxel 7.32 x 2.54 x 2.54 um (z, y, x). Channel 0 = Cam1 (505-545 nm, tissue
  structure), channel 1 = Cam2 (LP 585, DiI tracks). Unprocessed intensities. See `AGENTS.md` and
  `HFK004\pipeline_vs_stitchy\report.md` for how it compares with Stitchy.
- The brain was imaged upside down. The array has **not** been reoriented and carries no anatomical orientation metadata.
- Stitchy volume for the same brain: `HFK004\HFK004_DINP2_20261124_stichy\` (per-plane OME-TIFF). Its coordinates differ from
  ours (tile positions by up to ~15 um, ~148 um at one corner tile, and a different origin). Pick **one** volume before drawing
  track points.
- Ephys: `D:\Ephys\WT\spike_glx\HFK004\2026-10-26..28` (SpikeGLX, imec0) and `D:\Ephys\WT\processed\HFK004\<date>\ephys\`
  (`catgt`, `ks25`, `ks25_raw`, `qc_ks25`; Kilosort 2.5 output). `spike_glx\HFK004\notes.txt` exists (not read).
  Only folder names were listed; contents were not checked.

## Added later on 12-02
- HFK005 is also processed (`D:\Ephys\PVrChR\lightsheet\HFK005\fused\full.zarr`, same layout). Its Stitchy output is mis-stitched
  between tile columns (about 148 and 484 um): do not pick tracks on it.
- `HFK004\brainregister\` and `HFK004\brainregister_v2\` appeared from other work; they were not examined here. Check them before
  planning atlas registration from scratch.

## Gaps to close
1. Atlas registration of the sample to a template and CCF (ANTs SyN), including which template suits this tissue clearing.
2. Orientation: establish the anatomical direction of each array axis and left/right, using a known landmark (insertion side).
3. A converter from our volume to the layout the preprocessing expects (per-channel OME-Zarr at the needed resolution). Check
   the exact OME-Zarr version and axes it reads.
4. Neuroglancer (or equivalent) viewing and track annotation.
5. Ephys conversion from SpikeGLX + Kilosort 2.5 output to ALF; check the converter accepts these formats.
6. Windows or WSL/Linux for the preprocessing.

## Questions for the user
- Does the lab already have a route from Stitchy output to a `datapackage.json` (who does the atlas registration and the track
  annotation)? If so, matching its inputs may be simpler than building the AIND route.
- Which recordings and probe correspond to the DiI tracks in HFK004, and how many shanks?
- Is the AIND preprocessing the intended producer, or the older IBL workflow?
