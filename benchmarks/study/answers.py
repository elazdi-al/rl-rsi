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
    if name == "dijkstra_from_indices":
        # None marks an unreachable node in the published format.
        x,y = [np.array([[np.inf if v is None else v for v in row] for row in z["distances"]],float) for z in (a,r)]
        return x.shape==y.shape and not np.isnan(x).any() and np.allclose(x,y,rtol=1e-5,atol=1e-8)
    if name == "min_weight_assignment":
        from scipy.sparse import csr_matrix
        n = p["shape"][0]
        m = csr_matrix((p["data"],p["indices"],p["indptr"]),shape=(n,n)).toarray()
        present = csr_matrix((np.ones(len(p["data"])),p["indices"],p["indptr"]),shape=(n,n)).toarray()>0
        rows,cols = a["assignment"]["row_ind"],a["assignment"]["col_ind"]
        if sorted(rows)!=list(range(n)) or sorted(cols)!=list(range(n)) or not present[rows,cols].all():
            return False
        best = m[r["assignment"]["row_ind"],r["assignment"]["col_ind"]].sum()
        return abs(m[rows,cols].sum()-best)<=1e-8+1e-5*abs(best)
    if name == "fft_convolution":
        x,y = np.asarray(a["convolution"],float),np.asarray(r["convolution"],float)
        return x.shape==y.shape and np.isfinite(x).all() and np.allclose(x,y,rtol=1e-6,atol=1e-6)
    if name == "kd_tree":
        points,queries = np.asarray(p["points"],float),np.asarray(p["queries"],float)
        ids,d = np.asarray(a["indices"]),np.asarray(a["distances"],float)
        k = min(p["k"],len(points))
        if ids.shape!=(len(queries),k) or d.shape!=ids.shape or ids.dtype.kind not in "iu" or (ids<0).any() or (ids>=len(points)).any():
            return False
        from scipy.spatial.distance import cdist
        full = cdist(queries,points,"sqeuclidean")
        return (all(len(set(row))==k for row in ids.tolist()) and (np.diff(d,axis=1)>=-1e-5).all()
                and np.allclose(np.take_along_axis(full,ids,1),d,rtol=1e-4,atol=1e-4)
                and np.allclose(np.sort(np.partition(full,k-1,axis=1)[:,:k],axis=1),d,rtol=1e-4,atol=1e-4))
    if name == "aes_gcm_encryption":
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return (len(a["tag"])==16 and bytes(AESGCM(bytes(p["key"])).decrypt(bytes(p["nonce"]),
                bytes(a["ciphertext"])+bytes(a["tag"]),bytes(p["associated_data"])))==bytes(p["plaintext"]))
    if name == "earth_movers_distance":
        x,y = np.asarray(a["transport_plan"],float),np.asarray(r["transport_plan"],float)
        return x.shape==y.shape and np.isfinite(x).all() and np.allclose(x,y,rtol=1e-5,atol=1e-7)
    if name == "kmeans":
        X = np.asarray(p["X"],float)
        def loss(labels):
            labels = np.asarray(labels)
            return sum(((X[labels==c]-X[labels==c].mean(axis=0))**2).sum() for c in set(labels.tolist()))
        return (len(a)==len(X) and all(0<=c<p["k"] for c in a) and 0.95*loss(a)<=loss(r)+1e-5)
    raise KeyError(name)
