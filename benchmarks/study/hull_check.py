"""Study-only vectorization of the upstream hull checker's per-point containment test.

Appended to the task spec, with identical pack/unpack and timing functions.
"""
def check(case, reference, candidate):
    p, sol = prepare(None, case), unpack(candidate)
    ids = np.asarray(sol["hull_vertices"], dtype=int)
    hull = np.asarray(sol["hull_points"], dtype=float)
    points = p["points"]
    if (ids.ndim != 1 or len(ids) < 3 or len(np.unique(ids)) != len(ids)
            or (ids < 0).any() or (ids >= len(points)).any()
            or hull.shape != (len(ids), 2) or not np.allclose(hull, points[ids], atol=1e-6)):
        return False
    for i, a in enumerate(hull):
        b = hull[(i + 1) % len(hull)]
        u, v = a - hull[i - 1], b - a
        if u[0]*v[1] - u[1]*v[0] < 0:
            return False
        if (v[0]*(points[:, 1] - a[1]) - v[1]*(points[:, 0] - a[0]) < -1e-9).any():
            return False
    return True
