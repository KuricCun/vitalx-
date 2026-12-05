"""
Pure-Python CART Regression Ensemble & Linear Baseline for VitalX TinyML.

Provides deterministic, zero-dependency implementations of:
  - CARTRegressor (DecisionTreeRegressor)
  - PureRandomForestRegressor
  - PureExtraTreesRegressor
  - PureGradientBoostingRegressor
  - PureRidgeRegressor

Used automatically when scikit-learn is unavailable, and structured so its
exported flat-node representation matches sklearn.tree.Tree identically.
"""

from __future__ import annotations

import math
import random
import struct
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

_F32_STRUCT = struct.Struct("f")


def _f32(val: float) -> float:
    """Round Python float64 to exact IEEE-754 float32 for bit-exact C99 parity."""
    v = float(val)
    try:
        return _F32_STRUCT.unpack(_F32_STRUCT.pack(v))[0]
    except OverflowError:
        return math.copysign(math.inf, v)


@dataclass
class FlatTree:
    """Unified flat-array decision tree representation (sklearn & pure-Python compatible)."""
    feature: List[int]       # -1 for leaf, else 0..n_features-1
    threshold: List[float]   # split threshold for internal node, predicted value for leaf
    left: List[int]          # -1 for leaf
    right: List[int]         # -1 for leaf

    def predict_one(self, x: Sequence[float]) -> float:
        idx = 0
        while self.feature[idx] >= 0:
            if _f32(x[self.feature[idx]]) <= _f32(self.threshold[idx]):
                idx = self.left[idx]
            else:
                idx = self.right[idx]
        return self.threshold[idx]


class PureCARTRegressor:
    def __init__(
        self,
        max_depth: int = 5,
        min_samples_leaf: int = 4,
        max_features: Optional[int] = None,
        extra_random: bool = False,
        seed: int = 42,
    ) -> None:
        self.max_depth = max_depth
        self.min_samples_leaf = min_samples_leaf
        self.max_features = max_features
        self.extra_random = extra_random
        self.seed = seed
        self.tree_: Optional[FlatTree] = None

    def fit(self, X: Sequence[Sequence[float]], y: Sequence[float]) -> "PureCARTRegressor":
        rng = random.Random(self.seed)
        n_features = len(X[0])
        feat_list: List[int] = []
        thresh_list: List[float] = []
        left_list: List[int] = []
        right_list: List[int] = []

        def add_leaf(indices: List[int]) -> int:
            node_id = len(feat_list)
            mean_val = sum(y[i] for i in indices) / len(indices)
            feat_list.append(-1)
            thresh_list.append(mean_val)
            left_list.append(-1)
            right_list.append(-1)
            return node_id

        def build(indices: List[int], depth: int) -> int:
            n = len(indices)
            if depth >= self.max_depth or n < 2 * self.min_samples_leaf:
                return add_leaf(indices)

            y_vals = [y[i] for i in indices]
            y_sum = sum(y_vals)
            y_sq_sum = sum(v * v for v in y_vals)
            parent_sse = y_sq_sum - (y_sum * y_sum) / n
            if parent_sse <= 1e-9:
                return add_leaf(indices)

            if self.max_features is not None and self.max_features < n_features:
                cand_feats = rng.sample(range(n_features), self.max_features)
            else:
                cand_feats = list(range(n_features))

            best_gain = 1e-9
            best_feat = -1
            best_thresh = 0.0
            best_left: List[int] = []
            best_right: List[int] = []

            for f in cand_feats:
                vals = [_f32(X[i][f]) for i in indices]
                vmin = min(vals)
                vmax = max(vals)
                if vmax - vmin <= 1e-12:
                    continue

                if self.extra_random:
                    # ExtraTrees: evaluate a small set of random thresholds per feature (quantized to float32)
                    thresholds = [_f32(rng.uniform(vmin, vmax)) for _ in range(4)]
                    for t in thresholds:
                        l_idx = [i for i in indices if _f32(X[i][f]) <= t]
                        nl = len(l_idx)
                        nr = n - nl
                        if nl < self.min_samples_leaf or nr < self.min_samples_leaf:
                            continue
                        l_sum = sum(y[i] for i in l_idx)
                        r_sum = y_sum - l_sum
                        gain = (l_sum * l_sum) / nl + (r_sum * r_sum) / nr - (y_sum * y_sum) / n
                        if gain > best_gain:
                            best_gain = gain
                            best_feat = f
                            best_thresh = t
                            best_left = l_idx
                            best_right = [i for i in indices if _f32(X[i][f]) > t]
                else:
                    # Standard CART: sorted scan in IEEE-754 float32 matching C99 comparisons
                    paired = sorted(((_f32(X[i][f]), i) for i in indices), key=lambda p: p[0])
                    l_sum = 0.0
                    for pos in range(n - 1):
                        v_cur, idx_cur = paired[pos]
                        v_nxt, _ = paired[pos + 1]
                        l_sum += y[idx_cur]
                        nl = pos + 1
                        nr = n - nl
                        if nl < self.min_samples_leaf or nr < self.min_samples_leaf:
                            continue
                        if v_nxt <= v_cur or v_nxt - v_cur <= 1e-12:
                            continue
                        cand_thresh = _f32(v_cur + 0.5 * (v_nxt - v_cur))
                        if cand_thresh >= v_nxt or cand_thresh < v_cur:
                            cand_thresh = v_cur
                        r_sum = y_sum - l_sum
                        gain = (l_sum * l_sum) / nl + (r_sum * r_sum) / nr - (y_sum * y_sum) / n
                        if gain > best_gain:
                            best_gain = gain
                            best_feat = f
                            best_thresh = cand_thresh
                            best_left = [p[1] for p in paired[:nl]]
                            best_right = [p[1] for p in paired[nl:]]

            if best_feat < 0:
                return add_leaf(indices)

            node_id = len(feat_list)
            feat_list.append(best_feat)
            thresh_list.append(best_thresh)
            left_list.append(-1)
            right_list.append(-1)

            left_list[node_id] = build(best_left, depth + 1)
            right_list[node_id] = build(best_right, depth + 1)
            return node_id

        build(list(range(len(X))), 0)
        self.tree_ = FlatTree(feat_list, thresh_list, left_list, right_list)
        return self

    def predict(self, X: Sequence[Sequence[float]]) -> List[float]:
        assert self.tree_ is not None
        return [self.tree_.predict_one(row) for row in X]


class PureForestRegressor:
    """RandomForest (extra_random=False, bootstrap=True) or ExtraTrees (extra_random=True, bootstrap=False)."""

    def __init__(
        self,
        n_estimators: int = 24,
        max_depth: int = 5,
        min_samples_leaf: int = 4,
        max_features_ratio: float = 0.75,
        extra_random: bool = False,
        bootstrap: bool = True,
        seed: int = 42,
    ) -> None:
        self.n_estimators = n_estimators
        self.max_depth = max_depth
        self.min_samples_leaf = min_samples_leaf
        self.max_features_ratio = max_features_ratio
        self.extra_random = extra_random
        self.bootstrap = bootstrap
        self.seed = seed
        self.trees_: List[FlatTree] = []
        self.base_score_: float = 0.0
        self.scale_: float = 1.0

    def fit(self, X: Sequence[Sequence[float]], y: Sequence[float]) -> "PureForestRegressor":
        rng = random.Random(self.seed)
        n = len(X)
        n_features = len(X[0])
        max_feat = max(2, int(round(n_features * self.max_features_ratio)))
        self.trees_ = []
        self.base_score_ = 0.0
        self.scale_ = 1.0 / self.n_estimators

        for t in range(self.n_estimators):
            if self.bootstrap:
                idxs = [rng.randrange(n) for _ in range(n)]
            else:
                idxs = list(range(n))
            X_sub = [X[i] for i in idxs]
            y_sub = [y[i] for i in idxs]
            tree = PureCARTRegressor(
                max_depth=self.max_depth,
                min_samples_leaf=self.min_samples_leaf,
                max_features=max_feat,
                extra_random=self.extra_random,
                seed=self.seed + 1009 * (t + 1),
            ).fit(X_sub, y_sub)
            assert tree.tree_ is not None
            self.trees_.append(tree.tree_)
        return self

    def predict(self, X: Sequence[Sequence[float]]) -> List[float]:
        preds: List[float] = []
        for row in X:
            s = sum(tr.predict_one(row) for tr in self.trees_)
            preds.append(self.base_score_ + self.scale_ * s)
        return preds


class PureGBRRegressor:
    """Gradient Boosted Trees Regressor with squared error loss."""

    def __init__(
        self,
        n_estimators: int = 30,
        learning_rate: float = 0.10,
        max_depth: int = 3,
        min_samples_leaf: int = 5,
        seed: int = 42,
    ) -> None:
        self.n_estimators = n_estimators
        self.learning_rate = learning_rate
        self.max_depth = max_depth
        self.min_samples_leaf = min_samples_leaf
        self.seed = seed
        self.trees_: List[FlatTree] = []
        self.base_score_: float = 0.0
        self.scale_: float = learning_rate

    def fit(self, X: Sequence[Sequence[float]], y: Sequence[float]) -> "PureGBRRegressor":
        n = len(X)
        self.base_score_ = sum(y) / n
        self.scale_ = self.learning_rate
        self.trees_ = []
        preds = [self.base_score_] * n

        for t in range(self.n_estimators):
            residuals = [y[i] - preds[i] for i in range(n)]
            tree = PureCARTRegressor(
                max_depth=self.max_depth,
                min_samples_leaf=self.min_samples_leaf,
                max_features=None,
                extra_random=False,
                seed=self.seed + 2027 * (t + 1),
            ).fit(X, residuals)
            assert tree.tree_ is not None
            self.trees_.append(tree.tree_)
            for i in range(n):
                preds[i] += self.learning_rate * tree.tree_.predict_one(X[i])
        return self

    def predict(self, X: Sequence[Sequence[float]]) -> List[float]:
        out: List[float] = []
        for row in X:
            s = sum(tr.predict_one(row) for tr in self.trees_)
            out.append(self.base_score_ + self.scale_ * s)
        return out


class PureRidgeRegressor:
    """Closed-form Ridge Regression solved via Gaussian elimination (no numpy needed)."""

    def __init__(self, alpha: float = 1.0) -> None:
        self.alpha = alpha
        self.coef_: List[float] = []
        self.intercept_: float = 0.0

    def fit(self, X: Sequence[Sequence[float]], y: Sequence[float]) -> "PureRidgeRegressor":
        n = len(X)
        p = len(X[0])
        x_mean = [sum(X[i][j] for i in range(n)) / n for j in range(p)]
        y_mean = sum(y) / n

        # Build (Xc^T Xc + alpha I) w = Xc^T yc
        A = [[0.0] * p for _ in range(p)]
        b = [0.0] * p
        for i in range(n):
            xc = [X[i][j] - x_mean[j] for j in range(p)]
            yc = y[i] - y_mean
            for j in range(p):
                b[j] += xc[j] * yc
                for k in range(p):
                    A[j][k] += xc[j] * xc[k]
        for j in range(p):
            A[j][j] += self.alpha

        # Gaussian elimination with partial pivoting
        aug = [A[j][:] + [b[j]] for j in range(p)]
        for col in range(p):
            piv = max(range(col, p), key=lambda r: abs(aug[r][col]))
            aug[col], aug[piv] = aug[piv], aug[col]
            denom = aug[col][col]
            if abs(denom) < 1e-12:
                continue
            for r in range(col + 1, p):
                factor = aug[r][col] / denom
                for c in range(col, p + 1):
                    aug[r][c] -= factor * aug[col][c]

        w = [0.0] * p
        for r in range(p - 1, -1, -1):
            denom = aug[r][r]
            if abs(denom) < 1e-12:
                w[r] = 0.0
            else:
                s = aug[r][p] - sum(aug[r][c] * w[c] for c in range(r + 1, p))
                w[r] = s / denom

        self.coef_ = w
        self.intercept_ = y_mean - sum(w[j] * x_mean[j] for j in range(p))
        return self

    def predict(self, X: Sequence[Sequence[float]]) -> List[float]:
        return [
            self.intercept_ + sum(self.coef_[j] * row[j] for j in range(len(self.coef_)))
            for row in X
        ]


def extract_flat_trees(model) -> Tuple[List[FlatTree], float, float]:
    """
    Extract unified (trees, base_score, scale) from EITHER:
      - PureForestRegressor / PureGBRRegressor
      - sklearn RandomForestRegressor / ExtraTreesRegressor / GradientBoostingRegressor
    """
    if isinstance(model, (PureForestRegressor, PureGBRRegressor)):
        return model.trees_, float(model.base_score_), float(model.scale_)

    # scikit-learn ensemble support
    cls_name = type(model).__name__
    trees: List[FlatTree] = []
    if cls_name in ("RandomForestRegressor", "ExtraTreesRegressor"):
        for est in model.estimators_:
            tr = est.tree_
            feats = [int(f) if f >= 0 else -1 for f in tr.feature]
            thresh = [
                float(tr.threshold[i]) if tr.feature[i] >= 0 else float(tr.value[i].ravel()[0])
                for i in range(tr.node_count)
            ]
            left = [int(x) for x in tr.children_left]
            right = [int(x) for x in tr.children_right]
            trees.append(FlatTree(feats, thresh, left, right))
        return trees, 0.0, 1.0 / len(trees)

    if cls_name == "GradientBoostingRegressor":
        for arr in model.estimators_:
            est = arr[0]
            tr = est.tree_
            feats = [int(f) if f >= 0 else -1 for f in tr.feature]
            thresh = [
                float(tr.threshold[i]) if tr.feature[i] >= 0 else float(tr.value[i].ravel()[0])
                for i in range(tr.node_count)
            ]
            left = [int(x) for x in tr.children_left]
            right = [int(x) for x in tr.children_right]
            trees.append(FlatTree(feats, thresh, left, right))
        # Constant initial prediction
        init_val = float(model.init_.constant_.ravel()[0])
        return trees, init_val, float(model.learning_rate)

    raise TypeError(f"Unsupported model type for C99 export: {cls_name}")


def compute_metrics(y_true: Sequence[float], y_pred: Sequence[float]) -> dict:
    n = len(y_true)
    if n == 0:
        return {"mae": 0.0, "rmse": 0.0, "r2": 0.0, "max_err": 0.0}
    errs = [y_pred[i] - y_true[i] for i in range(n)]
    mae = sum(abs(e) for e in errs) / n
    rmse = math.sqrt(sum(e * e for e in errs) / n)
    max_err = max(abs(e) for e in errs)
    y_mean = sum(y_true) / n
    ss_tot = sum((v - y_mean) ** 2 for v in y_true)
    ss_res = sum(e * e for e in errs)
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 1e-9 else 0.0
    return {
        "mae": round(mae, 3),
        "rmse": round(rmse, 3),
        "r2": round(r2, 4),
        "max_err": round(max_err, 3),
    }
