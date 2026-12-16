"""Second implementation of answer predicates. Uses the task's decoder and stored optimum."""
import gzip
import hashlib
import math

import numpy as np


def valid(name, p, r, a):
    if name == "graph_isomorphism":
        m = a["mapping"]
        if any(type(i) != int for i in m) or sorted(m) != list(range(p["num_nodes"])):
            return False
        return ({frozenset((m[i],m[j])) for i,j in p["edges_g1"]} ==
                {frozenset(edge) for edge in p["edges_g2"]})
    if name == "max_flow_min_cost":
        f, cap, c, ref = [np.asarray(x,float) for x in (a,p["capacity"],p["cost"],r)]
        s,t = p["s"],p["t"]
        eps = 1e-5
        if f.shape != cap.shape or not np.isfinite(f).all():
            return False
        net = f.sum(axis=1)-f.sum(axis=0)
        return ((f>=-eps).all() and (f<=cap+eps).all() and not ((f>eps)&(f.T>eps)).any()
                and (f[:,s]<=eps).all() and (f[t]<=eps).all()
                and (abs(np.delete(net,[s,t]))<=eps).all() and abs(net[s]+net[t])<=eps
                and abs(f[s].sum()-ref[s].sum())<=eps and (c*(f-ref)).sum()<=eps)
    if name == "tsp":
        def cost(tour):
            return sum(p[i][j] for i,j in zip(tour,tour[1:]))
        return (all(type(i) is int for i in a) and a[0]==a[-1]==0
                and sorted(a[1:])==list(range(len(p))) and cost(a)<=cost(r))
    if name == "convex_hull":
        from scipy.spatial import ConvexHull
        points = np.asarray(p["points"])
        ids = np.asarray(a["hull_vertices"])
        ref = ConvexHull(points).vertices
        if ids.dtype.kind not in "iu" or ids.shape != ref.shape:
            return False
        pts = np.asarray(a["hull_points"])
        return (np.array_equal(np.roll(ids,-ids.argmin()), np.roll(ref,-ref.argmin()))
                and pts.shape == (len(ids),2) and np.allclose(pts,points[ids],atol=1e-6))
    if name == "kalman_filter":
        A,B,C,y,x0 = (np.asarray(p[k]) for k in ("A","B","C","y","x_initial"))
        keys = ("x_hat","w_hat","v_hat")
        x,w,v = (np.asarray(a[k],float) for k in keys)
        if any(z.shape != np.shape(r[k]) or not np.isfinite(z).all() for z,k in zip((x,w,v),keys)):
            return False
        def loss(w,v):
            return np.sum(np.square(w))+p["tau"]*np.sum(np.square(v))
        return (np.linalg.norm(x[0]-x0)<=1e-5 and
                max(np.linalg.norm(x[1:]-x[:-1]@A.T-w@B.T,axis=1))<=1e-5 and
                max(np.linalg.norm(y-x[:-1]@C.T-v,axis=1))<=1e-5 and
                loss(w,v)<=loss(r["w_hat"],r["v_hat"])*(1+1e-5))
    if name == "pca":
        v = np.asarray(a,float)
        eye = np.eye(p["n_components"])
        return (v.shape==np.shape(r) and np.allclose(v@v.T,eye,rtol=1e-4,atol=1e-5)
                and np.allclose(abs(v@np.asarray(r).T),eye,rtol=1e-4,atol=1e-5))
    if name in ("pagerank","ode_nbodyproblem"):
        if name=="pagerank":
            a,r = a["pagerank_scores"],r["pagerank_scores"]
            if min(a)<0 or not math.isclose(sum(a),1,rel_tol=1e-5,abs_tol=1e-8):
                return False
        return np.shape(a)==np.shape(r) and np.isfinite(a).all() and np.allclose(a,r,rtol=1e-5,atol=1e-8)
    if name == "sha256_hashing":
        return a["digest"]==hashlib.sha256(p["plaintext"]).digest()
    if name == "gzip_compression":
        import io
        data = bytes(a["compressed_data"])
        text = p["plaintext"]
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
            return f.read(len(text)+1)==text and len(data)<=math.ceil(1.001*len(gzip.compress(text,9,mtime=0)))
    raise KeyError(name)
