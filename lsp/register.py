"""Step 2: translation-only tile registration, coarse on the low-res copy, then refined at full resolution.

Coarse: pairwise 3-D phase correlation on each overlap (band-passed + tapered), a
quality score (Pearson r after alignment), outlier rejection, then a weighted
global least-squares solve. Tiles with no reliable link keep stage positions.
Refinement: the same overlaps are re-measured patch by patch on the full-res tiles
(the coarse pass alone left a ~3 px bias on a 15 %-overlap dataset).
"""
from __future__ import annotations

import numpy as np
import zarr
from scipy import ndimage as ndi
from scipy.signal.windows import tukey
from skimage.feature import match_template
from skimage.registration import phase_cross_correlation

from .convert import tile_paths


def _bandpass(v, zs):
    v = v.astype(np.float32)
    sig = np.array([zs, 1, 1], np.float32)
    return ndi.gaussian_filter(v, 1.0 * sig) - ndi.gaussian_filter(v, 8.0 * sig)


def _taper(shape, alpha=0.3):
    wz, wy, wx = (tukey(n, alpha) if n > 2 else np.ones(n) for n in shape)
    return (wz[:, None, None] * wy[None, :, None] * wx[None, None, :]).astype(np.float32)


def pair_shift(args: dict) -> dict:
    """Return the extra displacement (z,y,x; low-res px) that moves tile j onto tile i."""
    i, j = args["i"], args["j"]
    (zi0, zi1, yi0, yi1, xi0, xi1) = args["box_i"]
    (zj0, zj1, yj0, yj1, xj0, xj1) = args["box_j"]
    A = zarr.open(args["path_i"], "r")[zi0:zi1, yi0:yi1, xi0:xi1]
    B = zarr.open(args["path_j"], "r")[zj0:zj1, yj0:yj1, xj0:xj1]
    zs = args["zscale"]
    fa, fb = _bandpass(A, zs), _bandpass(B, zs)
    res = dict(i=i, j=j, shift=[0.0, 0.0, 0.0], q=0.0, ok=False)
    if fa.std() < 1e-3 or fb.std() < 1e-3:
        return res
    t = _taper(fa.shape)
    s, _, _ = phase_cross_correlation(fa * t, fb * t, upsample_factor=4, normalization="phase")
    s = np.asarray(s, float)
    shifted = ndi.shift(fb, s, order=1, mode="constant")
    m = np.ceil(np.abs(s)).astype(int) + 1
    sl = tuple(slice(k, n - k) if n > 2 * k + 2 else slice(None) for k, n in zip(m, fa.shape))
    a, b = fa[sl].ravel(), shifted[sl].ravel()
    q = float(np.corrcoef(a, b)[0, 1]) if a.std() > 0 and b.std() > 0 else 0.0
    res.update(shift=s.tolist(), q=q)
    lim = np.array(args["max_shift"], float)
    res["ok"] = bool(np.all(np.abs(s) <= lim) and q >= args["min_q"])
    return res


def build_pairs(proj, tiles, nz, ds, channel, tol=10):
    """Neighbouring tile pairs (same row or column) + overlap boxes in tile-local low-res px."""
    pairs = []
    for a in range(len(tiles)):
        for b in range(a + 1, len(tiles)):
            ta, tb = tiles[a], tiles[b]
            dx, dy = tb["x"] - ta["x"], tb["y"] - ta["y"]
            ox0, ox1 = max(ta["x"], tb["x"]), min(ta["x"] + ta["w"], tb["x"] + tb["w"])
            oy0, oy1 = max(ta["y"], tb["y"]), min(ta["y"] + ta["h"], tb["y"] + tb["h"])
            if ox1 <= ox0 or oy1 <= oy0 or not (abs(dx) <= tol or abs(dy) <= tol):
                continue

            def box(t):
                return (0, nz,
                        int((oy0 - t["y"]) // ds), int(np.ceil((oy1 - t["y"]) / ds)),
                        int((ox0 - t["x"]) // ds), int(np.ceil((ox1 - t["x"]) / ds)))
            bi, bj = box(ta), box(tb)
            # force identical sizes
            sz = [min(bi[k + 1] - bi[k], bj[k + 1] - bj[k]) for k in (0, 2, 4)]
            bi = (0, sz[0], bi[2], bi[2] + sz[1], bi[4], bi[4] + sz[2])
            bj = (0, sz[0], bj[2], bj[2] + sz[1], bj[4], bj[4] + sz[2])
            pairs.append(dict(
                i=ta["m"], j=tb["m"], box_i=bi, box_j=bj,
                path_i=str(tile_paths(proj.tiles_dir, ta["m"], channel)[1]),
                path_j=str(tile_paths(proj.tiles_dir, tb["m"], channel)[1]),
                zscale=proj.info()["px_xy_um"] * ds / proj.info()["px_z_um"],
            ))
    return pairs


# ---- full-resolution refinement --------------------------------------------
def _detail(a):
    a = a.astype(np.float32)
    return ndi.gaussian_filter(a, 1.0) - ndi.gaussian_filter(a, 10.0)


def _parabola(v):
    """Sub-voxel position of a peak from three samples around it."""
    d = v[0] - 2 * v[1] + v[2]
    return 0.0 if abs(d) < 1e-12 else float(np.clip(0.5 * (v[0] - v[2]) / d, -0.6, 0.6))


def build_refine_pairs(proj, pairs, offsets, tile_shape, channel):
    """The neighbour pairs of `build_pairs`, with each pair's coarse full-res displacement off_j - off_i (z,y,x)."""
    return [dict(i=p["i"], j=p["j"], rel=[int(v) for v in offsets[p["j"]] - offsets[p["i"]]], shape=tile_shape,
                 path_i=str(tile_paths(proj.tiles_dir, p["i"], channel)[0]),
                 path_j=str(tile_paths(proj.tiles_dir, p["j"], channel)[0])) for p in pairs]


def refine_pair(args: dict, patch=128, search=(4, 16, 16), grid=(9, 9, 2), min_q=0.5, min_patches=6) -> dict:
    """Measure off_j - off_i on the FULL-resolution tiles: many small patches of the overlap are located in the
    neighbouring tile (normalised cross-correlation, sub-voxel), and the median of the agreeing ones is taken.
    ok=False when too few patches agree (empty overlap, or the coarse estimate is further off than `search`)."""
    nz, h, w = args["shape"]
    rel = np.array(args["rel"])
    lo = np.maximum(rel, 0)                                   # overlap box in tile i
    hi = np.minimum(np.array([nz, h, w]) + rel, [nz, h, w])
    size = hi - lo
    res = dict(i=args["i"], j=args["j"], d=[float(v) for v in rel], q=0.0, n=0, ok=False)
    ph, pw = (int(min(patch, s - 8)) for s in size[1:])
    if size[0] < 1 or ph < 48 or pw < 48:
        return res
    along_y = size[1] >= size[2]                              # side-by-side tiles: the seam runs along y
    ny, nx = (grid[1], grid[2]) if along_y else (grid[2], grid[1])
    zs = np.unique(np.linspace(lo[0], hi[0] - 1, grid[0] + 2)[1:-1].astype(int))
    ys = np.unique(np.linspace(lo[1] + 4, hi[1] - 4 - ph, ny).astype(int))
    xs = np.unique(np.linspace(lo[2] + 4, hi[2] - 4 - pw, nx).astype(int))
    A, B = zarr.open(args["path_i"], "r"), zarr.open(args["path_j"], "r")
    rz, ry, rx = search
    found = []
    for z in zs:
        z0, z1 = max(z - rel[0] - rz, 0), min(z - rel[0] + rz + 1, nz)
        if z1 - z0 < 3:
            continue
        plane = np.asarray(A[int(z)])
        stack = np.asarray(B[int(z0):int(z1)])
        for y in ys:
            for x in xs:
                a = _detail(plane[y:y + ph, x:x + pw])
                if a.std() < 1e-3:
                    continue
                py, px = y - rel[1], x - rel[2]               # predicted position in tile j
                y0, y1 = max(py - ry, 0), min(py + ph + ry, h)
                x0, x1 = max(px - rx, 0), min(px + pw + rx, w)
                if y1 - y0 < ph + 2 or x1 - x0 < pw + 2:
                    continue
                cc = np.stack([match_template(_detail(s[y0:y1, x0:x1]), a) for s in stack])
                k, u, v = np.unravel_index(np.argmax(cc), cc.shape)
                q = float(cc[k, u, v])
                if q < min_q or not (0 < k < cc.shape[0] - 1 and 0 < u < cc.shape[1] - 1 and 0 < v < cc.shape[2] - 1):
                    continue                                  # weak, or at the edge of the search window
                found.append((z - (z0 + k + _parabola(cc[k - 1:k + 2, u, v])),
                              y - (y0 + u + _parabola(cc[k, u - 1:u + 2, v])),
                              x - (x0 + v + _parabola(cc[k, u, v - 1:v + 2])), q))
    if len(found) < min_patches:
        return res
    f = np.array(found)
    agree = np.all(np.abs(f[:, :3] - np.median(f[:, :3], axis=0)) <= (1.5, 3.0, 3.0), axis=1)
    if agree.sum() < min_patches or agree.mean() < 0.5:
        return res
    res.update(d=[float(v) for v in np.median(f[agree, :3], axis=0)], q=float(np.median(f[agree, 3])),
               n=int(agree.sum()), ok=True)
    return res


def solve_refined(offsets, results):
    """Correct the coarse offsets (n,3 full-res voxels) with the refined pair measurements. Tiles without a
    refined link keep their coarse position. Returns (offsets float (n,3), results with 'used' set)."""
    offsets = np.asarray(offsets, float)
    for r in results:
        r["shift"] = (np.array(r["d"]) - (offsets[r["j"]] - offsets[r["i"]])).tolist()
    D = solve_global(len(offsets), results, min_resid=1.0)
    return offsets + D, results


def link_groups(n, results):
    """Groups of tiles joined by used links, largest first. More than one group means the groups are placed
    relative to each other only by stage positions."""
    parent = list(range(n))

    def root(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k
    for r in results:
        if r["used"]:
            parent[root(r["i"])] = root(r["j"])
    groups = {}
    for k in range(n):
        groups.setdefault(root(k), []).append(k)
    return sorted(groups.values(), key=len, reverse=True)


def solve_global(n, results, prior=0.01, reject_k=3.0, min_resid=2.0):
    """Weighted least squares for per-tile deltas; the worst link is dropped until the rest agree."""
    keep = [r for r in results if r["ok"]]
    # Drop the single worst-fitting link at a time until all links agree (loop consistency).
    while True:
        D = _lstsq(n, keep, prior)
        if not keep:
            break
        resid = np.array([np.linalg.norm(D[r["j"]] - D[r["i"]] - np.array(r["shift"])) for r in keep])
        worst = int(np.argmax(resid))
        if resid[worst] <= min_resid * 2:
            break
        keep.pop(worst)
    kept = {(r["i"], r["j"]) for r in keep}
    for r in results:
        r["used"] = (r["i"], r["j"]) in kept
    return D


def _lstsq(n, edges, prior):
    rows, rhs, w = [], [], []
    for r in edges:
        row = np.zeros(n)
        row[r["j"]], row[r["i"]] = 1, -1
        rows.append(row); rhs.append(r["shift"]); w.append(max(r["q"], 0.05))
    for k in range(n):
        row = np.zeros(n); row[k] = 1
        rows.append(row); rhs.append([0, 0, 0]); w.append(prior)
    A, b, W = np.array(rows), np.array(rhs), np.sqrt(np.array(w))[:, None]
    D, *_ = np.linalg.lstsq(A * W, b * W, rcond=None)
    return D
