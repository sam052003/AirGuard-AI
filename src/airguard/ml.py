"""W3｜PM2.5 1／3／6h 機器學習模型（Ridge、Random Forest、XGBoost）、無洩漏 5 折前向驗證與推論介面。

嚴格遵守：
- 沿用 W2 Frozen Split Manifest（w2.split.v2）與來源完整性／官方來源證據分離語意，不重新切分既有真實資料。
- W3 開發階段絕不將 Test 用於訓練、調參或評分（完整原始資料僅用於 Frozen Split Manifest 雜湊核對，Test 預設永久密封）；禁止參考 W2 已揭露之 Test 指標挑選模型或參數。
- 5 折 Validation 採嚴格因果擴張視窗前向重擬合（Expanding-Window Rolling-Origin Retraining）：
  第 k 折之 Imputer、Scaler 與模型只使用 target_at_utc < fold_k_start_utc 的歷史資料擬合。
- 同一批目標時間點同時比較 Persistence、Seasonal Naive (24h)、Ridge、Random Forest、XGBoost，
  報告全五模型共同交集指標、各模型對 Persistence 配對指標與各模型覆蓋率。
- 提供 W4／W5 可重用之版本化模型載入與推論介面（PM25ForecastService），驗證模型雜湊與特徵版本，缺資料時安全降級。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

import joblib
import numpy as np
import scipy
import sklearn
import xgboost
from sklearn.ensemble import RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from xgboost import XGBRegressor

from .baselines import (
    ALLOWED_HORIZONS,
    ALLOWED_SOURCE_KINDS,
    ELEVATED_PM25_THRESHOLD_UG_M3,
    SPLIT_MANIFEST_VERSION,
    DataLeakageError,
    _git_head_sha,
    _require_aware_utc,
    compute_canonical_series_sha256,
    compute_chronological_splits,
    compute_regression_metrics,
    compute_skill_score,
    evaluate_station_baselines,
    load_hourly_pm25_source,
    summarize_data_origin,
    verify_split_manifest,
)
from .features import (
    DEFAULT_MIN_VALID_HISTORY_24H,
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    build_supervised_samples,
    extract_origin_features,
    get_feature_schema,
    index_station_series,
)
from .moenv import (
    ALLOWED_DUPLICATE_POLICIES,
    MAX_VALID_PM25_UG_M3,
    TW,
    UTC,
    VALID_PM25_UNITS,
    DataError,
    _timestamp,
    quality_summary,
    station_month_quality_report,
    validate_max_valid_pm25,
    validate_station_id,
)

W3_SCHEMA_VERSION = "w3.v1"
MODEL_BUNDLE_SCHEMA_VERSION = "w3.model_bundle.v1"
INFERENCE_INPUT_CONTRACT_VERSION = "w3.inference_input.v1"
ML_MODELS: tuple[str, ...] = ("ridge", "random_forest", "xgboost")
ALL_COMPARED_MODELS: tuple[str, ...] = (
    "persistence",
    "seasonal_naive_24h",
    "ridge",
    "random_forest",
    "xgboost",
)
DEFAULT_RANDOM_SEED = 42
DEFAULT_INFERENCE_MAX_OBSERVATION_AGE_HOURS = 2
DEFAULT_INFERENCE_MIN_VALID_HISTORY_24H = 6
ALLOWED_QUALITY_FLAGS = frozenset({"ok", "missing", "invalid"})
ALLOWED_PM25_POLLUTANTS = frozenset({"PM2.5", "PM₂.₅"})


class ModelCompatibilityError(ValueError):
    """模型檔案雜湊、版本、特徵規格或站點不相容錯誤。"""


def get_runtime_versions() -> dict[str, str]:
    """回傳目前執行環境之 Python 與核心 ML 套件版本。"""
    return {
        "python": sys.version.split()[0],
        "numpy": getattr(np, "__version__", "unknown"),
        "scipy": getattr(scipy, "__version__", "unknown"),
        "scikit_learn": getattr(sklearn, "__version__", "unknown"),
        "joblib": getattr(joblib, "__version__", "unknown"),
        "xgboost": getattr(xgboost, "__version__", "unknown"),
    }


def get_hyperparameter_grids(*, fast_grid: bool = False) -> dict[str, list[dict[str, Any]]]:
    """回傳有限且固定的候選超參數搜尋格點。"""
    if fast_grid:
        return {
            "ridge": [
                {"alpha": 1.0},
                {"alpha": 10.0},
            ],
            "random_forest": [
                {
                    "n_estimators": 20,
                    "max_depth": 6,
                    "min_samples_leaf": 2,
                    "max_features": 0.7,
                },
            ],
            "xgboost": [
                {
                    "n_estimators": 20,
                    "max_depth": 3,
                    "learning_rate": 0.1,
                    "subsample": 0.8,
                    "colsample_bytree": 0.8,
                    "reg_lambda": 1.0,
                },
            ],
        }
    return {
        "ridge": [
            {"alpha": 0.1},
            {"alpha": 1.0},
            {"alpha": 10.0},
            {"alpha": 100.0},
        ],
        "random_forest": [
            {
                "n_estimators": 150,
                "max_depth": 10,
                "min_samples_leaf": 5,
                "max_features": 0.7,
            },
            {
                "n_estimators": 150,
                "max_depth": 16,
                "min_samples_leaf": 3,
                "max_features": 0.7,
            },
            {
                "n_estimators": 200,
                "max_depth": 12,
                "min_samples_leaf": 10,
                "max_features": "sqrt",
            },
        ],
        "xgboost": [
            {
                "n_estimators": 150,
                "max_depth": 4,
                "learning_rate": 0.05,
                "subsample": 0.8,
                "colsample_bytree": 0.8,
                "reg_lambda": 1.0,
            },
            {
                "n_estimators": 250,
                "max_depth": 4,
                "learning_rate": 0.05,
                "subsample": 0.8,
                "colsample_bytree": 0.8,
                "reg_lambda": 5.0,
            },
            {
                "n_estimators": 200,
                "max_depth": 6,
                "learning_rate": 0.03,
                "subsample": 0.8,
                "colsample_bytree": 0.8,
                "reg_lambda": 5.0,
            },
            {
                "n_estimators": 200,
                "max_depth": 3,
                "learning_rate": 0.08,
                "subsample": 0.8,
                "colsample_bytree": 0.8,
                "reg_lambda": 1.0,
            },
        ],
    }


def build_ml_pipeline(
    model_name: str,
    params: Mapping[str, Any],
    *,
    random_seed: int = DEFAULT_RANDOM_SEED,
    n_jobs: int = 1,
) -> Pipeline:
    """建立含訓練期專屬補值（與 Ridge 標準化）之 scikit-learn Pipeline。"""
    if model_name not in ML_MODELS:
        raise ValueError(f"不支援的 ML 模型：{model_name}（僅允許 {ML_MODELS}）")
    if n_jobs == 0:
        raise ValueError("n_jobs 不可為 0")

    imputer = SimpleImputer(strategy="median", keep_empty_features=True)
    if model_name == "ridge":
        alpha = float(params["alpha"])
        if not math.isfinite(alpha) or alpha <= 0.0:
            raise ValueError(f"Ridge alpha 必須為有限正數：{alpha}")
        return Pipeline([
            ("imputer", imputer),
            ("scaler", StandardScaler()),
            ("model", Ridge(alpha=alpha, random_state=random_seed)),
        ])

    if model_name == "random_forest":
        return Pipeline([
            ("imputer", imputer),
            (
                "model",
                RandomForestRegressor(
                    n_estimators=int(params["n_estimators"]),
                    max_depth=int(params["max_depth"]) if params.get("max_depth") is not None else None,
                    min_samples_leaf=int(params["min_samples_leaf"]),
                    max_features=params["max_features"],
                    random_state=random_seed,
                    n_jobs=n_jobs,
                ),
            ),
        ])

    # xgboost
    return Pipeline([
        ("imputer", imputer),
        (
            "model",
            XGBRegressor(
                n_estimators=int(params["n_estimators"]),
                max_depth=int(params["max_depth"]),
                learning_rate=float(params["learning_rate"]),
                subsample=float(params["subsample"]),
                colsample_bytree=float(params["colsample_bytree"]),
                reg_lambda=float(params["reg_lambda"]),
                tree_method="hist",
                objective="reg:squarederror",
                random_state=random_seed,
                n_jobs=n_jobs,
                verbosity=0,
            ),
        ),
    ])


def _predict_non_negative(pipeline: Pipeline, X: np.ndarray) -> np.ndarray:
    """執行預測、檢查非有限值並依物理非負下限裁切至 >= 0.0 μg/m³。"""
    preds = np.asarray(pipeline.predict(X), dtype=np.float64)
    if not np.all(np.isfinite(preds)):
        raise DataError("模型預測結果包含非有限數值（NaN 或 Infinity）")
    return np.maximum(0.0, preds)


def _compute_validation_folds(
    val_start: datetime,
    val_end: datetime,
    *,
    rolling_folds: int = 5,
) -> list[dict[str, Any]]:
    """將 validation 區間依時間先後切分為連續折（與 W2 邊界完全一致）。"""
    if rolling_folds < 1:
        raise ValueError("rolling_folds 必須至少為 1")
    start = _require_aware_utc(val_start, name="val_start")
    end = _require_aware_utc(val_end, name="val_end")
    total_val_hours = int((end - start).total_seconds() // 3600) + 1
    actual_folds = min(rolling_folds, total_val_hours)
    base_size = total_val_hours // actual_folds
    remainder = total_val_hours % actual_folds

    folds: list[dict[str, Any]] = []
    offset = 0
    for fold_idx in range(actual_folds):
        fold_len = base_size + (1 if fold_idx < remainder else 0)
        f_start = start + timedelta(hours=offset)
        f_end = f_start + timedelta(hours=fold_len - 1)
        offset += fold_len
        folds.append({
            "fold_index": fold_idx + 1,
            "timeline_hours": fold_len,
            "start_dt": f_start,
            "end_dt": f_end,
            "start_utc": f_start.isoformat(),
            "end_utc": f_end.isoformat(),
            "start_local": f_start.astimezone(TW).isoformat(),
            "end_local": f_end.astimezone(TW).isoformat(),
        })
    return folds


def _extract_xy(samples: Sequence[Mapping[str, Any]]) -> tuple[np.ndarray, np.ndarray]:
    if not samples:
        return np.empty((0, len(FEATURE_NAMES)), dtype=np.float64), np.empty((0,), dtype=np.float64)
    X = np.asarray([s["features"] for s in samples], dtype=np.float64)
    y = np.asarray([s["y_true"] for s in samples], dtype=np.float64)
    return X, y


def _evaluate_candidate_expanding_cv(
    model_name: str,
    params: Mapping[str, Any],
    dev_samples: Sequence[Mapping[str, Any]],
    folds: Sequence[Mapping[str, Any]],
    *,
    random_seed: int,
    n_jobs: int,
) -> dict[str, Any]:
    """對單一模型候選超參數執行嚴格因果擴張視窗多折重擬合驗證。

    第 k 折訓練集僅包含 target_at_utc < fold_k_start_utc 且具足夠歷史特徵的樣本，
    每折獨立重新 fit Imputer、Scaler 與模型，絕不讀取當折或未來資料。
    """
    oof_preds: dict[str, float] = {}
    oof_skip_reasons: Counter[str] = Counter()
    fold_records: list[dict[str, Any]] = []
    total_fit_sec = 0.0

    for fold in folds:
        f_start: datetime = fold["start_dt"]
        f_end: datetime = fold["end_dt"]

        fold_train = [
            s
            for s in dev_samples
            if s["_target_dt"] < f_start and s["feature_availability"]["eligible_for_ml"]
        ]
        fold_val = [
            s
            for s in dev_samples
            if f_start <= s["_target_dt"] <= f_end
        ]

        # 防洩漏斷言：確保所有訓練樣本目標與起點皆嚴格早於驗證折起點
        for tr_s in fold_train:
            if tr_s["_target_dt"] >= f_start or tr_s["_origin_dt"] >= tr_s["_target_dt"]:
                raise DataLeakageError("偵測到折內訓練樣本跨越驗證折邊界或違反因果順序")

        fold_val_eligible = [s for s in fold_val if s["feature_availability"]["eligible_for_ml"]]
        for s in fold_val:
            if not s["feature_availability"]["eligible_for_ml"]:
                oof_skip_reasons[s["feature_availability"]["skip_reason"] or "insufficient_recent_history"] += 1

        train_target_start = fold_train[0]["target_at_utc"] if fold_train else None
        train_target_end = fold_train[-1]["target_at_utc"] if fold_train else None

        if len(fold_train) < 2 or not fold_val_eligible:
            skip_code = "insufficient_train_samples" if len(fold_train) < 2 else "no_eligible_val_samples"
            if len(fold_train) < 2:
                oof_skip_reasons[skip_code] += len(fold_val_eligible)
            fold_records.append({
                "fold_index": fold["fold_index"],
                "retrained_per_fold": True,
                "train_target_start_utc": train_target_start,
                "train_target_end_utc": train_target_end,
                "n_train_samples": len(fold_train),
                "n_val_eligible": len(fold_val),
                "n_val_predicted": 0,
                "fit_duration_sec": 0.0,
                "mae_ug_m3": None,
                "rmse_ug_m3": None,
                "bias_ug_m3": None,
                "status": skip_code,
            })
            continue

        X_tr, y_tr = _extract_xy(fold_train)
        X_va, y_va = _extract_xy(fold_val_eligible)

        pipeline = build_ml_pipeline(
            model_name,
            params,
            random_seed=random_seed,
            n_jobs=n_jobs,
        )
        t0 = time.perf_counter()
        pipeline.fit(X_tr, y_tr)
        fit_sec = time.perf_counter() - t0
        total_fit_sec += fit_sec

        preds = _predict_non_negative(pipeline, X_va)
        for sample_obj, pred_val in zip(fold_val_eligible, preds):
            oof_preds[sample_obj["target_at_utc"]] = float(pred_val)

        fold_metrics = compute_regression_metrics(y_va.tolist(), preds.tolist())
        fold_records.append({
            "fold_index": fold["fold_index"],
            "retrained_per_fold": True,
            "train_target_start_utc": train_target_start,
            "train_target_end_utc": train_target_end,
            "n_train_samples": len(fold_train),
            "n_val_eligible": len(fold_val),
            "n_val_predicted": len(fold_val_eligible),
            "fit_duration_sec": round(fit_sec, 4),
            **fold_metrics,
            "status": "ok",
        })

    # 計算跨全折合併之 OOF 指標
    val_obs: list[float] = []
    val_pred: list[float] = []
    for s in dev_samples:
        key = s["target_at_utc"]
        if key in oof_preds:
            val_obs.append(s["y_true"])
            val_pred.append(oof_preds[key])

    pooled_metrics = compute_regression_metrics(val_obs, val_pred)
    fold_maes = [f["mae_ug_m3"] for f in fold_records if f["mae_ug_m3"] is not None]
    mean_fold_mae = round(sum(fold_maes) / len(fold_maes), 6) if fold_maes else None
    std_fold_mae = (
        round(math.sqrt(sum((x - mean_fold_mae) ** 2 for x in fold_maes) / len(fold_maes)), 6)
        if fold_maes and mean_fold_mae is not None
        else None
    )

    return {
        "hyperparameters": dict(params),
        "n_predicted": len(val_pred),
        "pooled_validation_metrics": pooled_metrics,
        "mean_fold_mae_ug_m3": mean_fold_mae,
        "std_fold_mae_ug_m3": std_fold_mae,
        "total_cv_fit_duration_sec": round(total_fit_sec, 4),
        "fold_records": fold_records,
        "oof_preds": oof_preds,
        "oof_skip_reasons": dict(sorted(oof_skip_reasons.items())),
    }


def _evaluate_horizon_for_station(
    dev_series: Mapping[datetime, Mapping[str, Any]],
    *,
    station_id: str,
    train_start: datetime,
    train_end: datetime,
    val_start: datetime,
    val_end: datetime,
    horizon_h: int,
    folds: Sequence[Mapping[str, Any]],
    grids: Mapping[str, Sequence[Mapping[str, Any]]],
    random_seed: int,
    n_jobs: int,
    min_valid_history_24h: int,
    fit_final_models: bool,
    top_failure_limit: int = 5,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """針對單一測站與單一時距完成五模型驗證、超參數選擇、分層與失敗案例分析。"""
    dev_ds = build_supervised_samples(
        dev_series,
        train_start,
        val_end,
        horizon_h,
        station_id=station_id,
        min_valid_history_24h=min_valid_history_24h,
        max_series_utc=val_end,
    )
    all_dev_samples = dev_ds["samples"]
    for s in all_dev_samples:
        s["_target_dt"] = _timestamp(s["target_at_utc"])
        s["_origin_dt"] = _timestamp(s["origin_at_utc"])

    train_samples = [s for s in all_dev_samples if train_start <= s["_target_dt"] <= train_end]
    val_samples = [s for s in all_dev_samples if val_start <= s["_target_dt"] <= val_end]

    val_timeline_hours = int((val_end - val_start).total_seconds() // 3600) + 1
    n_val_eligible = len(val_samples)

    # 1) 對三種 ML 模型執行 5 折擴張視窗驗證與超參數選擇
    selected_cv: dict[str, dict[str, Any]] = {}
    candidate_summaries: dict[str, list[dict[str, Any]]] = {}
    for model_name in ML_MODELS:
        cand_list = grids[model_name]
        evaluated_cands: list[dict[str, Any]] = []
        for idx, params in enumerate(cand_list):
            res = _evaluate_candidate_expanding_cv(
                model_name,
                params,
                all_dev_samples,
                folds,
                random_seed=random_seed,
                n_jobs=n_jobs,
            )
            res["_candidate_index"] = idx
            evaluated_cands.append(res)

        candidate_summaries[model_name] = [
            {
                "candidate_index": c["_candidate_index"],
                "hyperparameters": c["hyperparameters"],
                "n_predicted": c["n_predicted"],
                "pooled_mae_ug_m3": c["pooled_validation_metrics"]["mae_ug_m3"],
                "pooled_rmse_ug_m3": c["pooled_validation_metrics"]["rmse_ug_m3"],
                "mean_fold_mae_ug_m3": c["mean_fold_mae_ug_m3"],
                "std_fold_mae_ug_m3": c["std_fold_mae_ug_m3"],
                "total_cv_fit_duration_sec": c["total_cv_fit_duration_sec"],
            }
            for c in evaluated_cands
        ]

        valid_cands = [
            c for c in evaluated_cands if c["pooled_validation_metrics"]["mae_ug_m3"] is not None
        ]
        if valid_cands:
            best = min(
                valid_cands,
                key=lambda c: (
                    c["pooled_validation_metrics"]["mae_ug_m3"],
                    c["pooled_validation_metrics"]["rmse_ug_m3"],
                    c["_candidate_index"],
                ),
            )
        else:
            best = evaluated_cands[0]
        selected_cv[model_name] = best

    # 2) 整理所有 5 模型在 Validation 區間之逐樣本預測對照表
    preds_by_model: dict[str, dict[str, float]] = {
        "persistence": {},
        "seasonal_naive_24h": {},
    }
    skip_reasons_by_model: dict[str, Counter[str]] = {
        "persistence": Counter(),
        "seasonal_naive_24h": Counter(),
    }
    for s in val_samples:
        tk = s["target_at_utc"]
        if s["persistence_pred"] is not None:
            preds_by_model["persistence"][tk] = float(s["persistence_pred"])
        else:
            skip_reasons_by_model["persistence"][s["persistence_err"] or "missing_origin"] += 1
        if s["seasonal_pred"] is not None:
            preds_by_model["seasonal_naive_24h"][tk] = float(s["seasonal_pred"])
        else:
            skip_reasons_by_model["seasonal_naive_24h"][s["seasonal_err"] or "missing_seasonal_lag"] += 1

    for model_name in ML_MODELS:
        preds_by_model[model_name] = dict(selected_cv[model_name]["oof_preds"])
        skip_reasons_by_model[model_name] = Counter(selected_cv[model_name]["oof_skip_reasons"])

    # 3) 各模型自有覆蓋範圍指標（all_available_for_model）
    per_model_results: dict[str, Any] = {}
    top_failures: dict[str, list[dict[str, Any]]] = {}
    for model_name in ALL_COMPARED_MODELS:
        m_obs: list[float] = []
        m_pred: list[float] = []
        err_records: list[dict[str, Any]] = []
        pmap = preds_by_model[model_name]
        for s in val_samples:
            tk = s["target_at_utc"]
            if tk in pmap:
                y_true = s["y_true"]
                y_hat = pmap[tk]
                m_obs.append(y_true)
                m_pred.append(y_hat)
                err_records.append({
                    "origin_at_utc": s["origin_at_utc"],
                    "target_at_utc": tk,
                    "target_at_local": s["target_at_local"],
                    "observed_pm25_ug_m3": round(y_true, 4),
                    "predicted_pm25_ug_m3": round(y_hat, 4),
                    "abs_error_ug_m3": round(abs(y_hat - y_true), 4),
                    "persistence_predicted_ug_m3": (
                        round(s["persistence_pred"], 4) if s["persistence_pred"] is not None else None
                    ),
                })

        n_pred = len(m_obs)
        n_miss = n_val_eligible - n_pred
        metrics = compute_regression_metrics(m_obs, m_pred)
        entry: dict[str, Any] = {
            "n_eligible": n_val_eligible,
            "n_predicted": n_pred,
            "n_missing": n_miss,
            "coverage_over_eligible": round(n_pred / n_val_eligible, 6) if n_val_eligible else None,
            "missing_ratio_over_eligible": round(n_miss / n_val_eligible, 6) if n_val_eligible else None,
            **metrics,
            "skip_reasons": dict(sorted(skip_reasons_by_model[model_name].items())),
        }
        if model_name in ML_MODELS:
            entry["selected_hyperparameters"] = selected_cv[model_name]["hyperparameters"]
            entry["mean_fold_mae_ug_m3"] = selected_cv[model_name]["mean_fold_mae_ug_m3"]
            entry["std_fold_mae_ug_m3"] = selected_cv[model_name]["std_fold_mae_ug_m3"]
            entry["total_cv_fit_duration_sec"] = selected_cv[model_name]["total_cv_fit_duration_sec"]
        per_model_results[model_name] = entry
        top_failures[model_name] = sorted(
            err_records,
            key=lambda e: (-e["abs_error_ug_m3"], e["target_at_utc"]),
        )[:top_failure_limit]

    # 4) 各模型對 Persistence 之兩兩共同目標樣本比較（pairwise_vs_persistence）
    pairwise_vs_persistence: dict[str, Any] = {}
    pers_map = preds_by_model["persistence"]
    for model_name in ALL_COMPARED_MODELS:
        if model_name == "persistence":
            continue
        pmap = preds_by_model[model_name]
        p_obs, p_pers, p_mod = [], [], []
        for s in val_samples:
            tk = s["target_at_utc"]
            if tk in pers_map and tk in pmap:
                p_obs.append(s["y_true"])
                p_pers.append(pers_map[tk])
                p_mod.append(pmap[tk])
        n_pair = len(p_obs)
        mod_m = compute_regression_metrics(p_obs, p_mod)
        pers_m = compute_regression_metrics(p_obs, p_pers)
        skill, skill_reason = compute_skill_score(
            mod_m["mae_ug_m3"], pers_m["mae_ug_m3"], n_matched=n_pair
        )
        delta_mae = (
            round(mod_m["mae_ug_m3"] - pers_m["mae_ug_m3"], 6)
            if mod_m["mae_ug_m3"] is not None and pers_m["mae_ug_m3"] is not None
            else None
        )
        pairwise_vs_persistence[model_name] = {
            "n_matched": n_pair,
            "model_mae_ug_m3": mod_m["mae_ug_m3"],
            "model_rmse_ug_m3": mod_m["rmse_ug_m3"],
            "model_bias_ug_m3": mod_m["bias_ug_m3"],
            "persistence_mae_ug_m3": pers_m["mae_ug_m3"],
            "persistence_rmse_ug_m3": pers_m["rmse_ug_m3"],
            "delta_mae_vs_persistence_ug_m3": delta_mae,
            "skill_mae": skill,
            "skill_reason": skill_reason,
        }

    # 5) 全五模型共同交集公平比較（all_models_matched_comparison）＋高污染分層＋逐月分層
    common_samples = [
        s
        for s in val_samples
        if all(s["target_at_utc"] in preds_by_model[m] for m in ALL_COMPARED_MODELS)
    ]
    n_common = len(common_samples)
    common_obs = [s["y_true"] for s in common_samples]
    common_pers_preds = [preds_by_model["persistence"][s["target_at_utc"]] for s in common_samples]
    common_pers_metrics = compute_regression_metrics(common_obs, common_pers_preds)

    all_matched_models: dict[str, Any] = {}
    for model_name in ALL_COMPARED_MODELS:
        m_preds = [preds_by_model[model_name][s["target_at_utc"]] for s in common_samples]
        m_metrics = compute_regression_metrics(common_obs, m_preds)
        skill, skill_reason = compute_skill_score(
            m_metrics["mae_ug_m3"], common_pers_metrics["mae_ug_m3"], n_matched=n_common
        )
        delta_mae = (
            round(m_metrics["mae_ug_m3"] - common_pers_metrics["mae_ug_m3"], 6)
            if m_metrics["mae_ug_m3"] is not None and common_pers_metrics["mae_ug_m3"] is not None
            else None
        )
        all_matched_models[model_name] = {
            **m_metrics,
            "delta_mae_vs_persistence_ug_m3": delta_mae,
            "skill_mae": skill,
            "skill_reason": skill_reason,
        }

    # 高污染分析分層（35.5 μg/m³ 為分析分層門檻，非醫療安全標準）
    regime_buckets: dict[str, list[Mapping[str, Any]]] = {
        "normal_lt_35_5": [],
        "elevated_ge_35_5": [],
    }
    monthly_buckets: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for s in common_samples:
        if s["y_true"] >= ELEVATED_PM25_THRESHOLD_UG_M3:
            regime_buckets["elevated_ge_35_5"].append(s)
        else:
            regime_buckets["normal_lt_35_5"].append(s)
        month_key = s["target_at_local"][:7]
        monthly_buckets[month_key].append(s)

    def _summarize_bucket(bucket_samples: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        bn = len(bucket_samples)
        b_obs = [s["y_true"] for s in bucket_samples]
        b_pers = [preds_by_model["persistence"][s["target_at_utc"]] for s in bucket_samples]
        b_pers_m = compute_regression_metrics(b_obs, b_pers)
        out: dict[str, Any] = {"n_matched": bn, "models": {}}
        for m in ALL_COMPARED_MODELS:
            b_preds = [preds_by_model[m][s["target_at_utc"]] for s in bucket_samples]
            bm = compute_regression_metrics(b_obs, b_preds)
            sk, sk_r = compute_skill_score(bm["mae_ug_m3"], b_pers_m["mae_ug_m3"], n_matched=bn)
            out["models"][m] = {
                **bm,
                "skill_mae": sk,
                "skill_reason": sk_r,
            }
        return out

    regime_summary = {
        name: _summarize_bucket(items) for name, items in regime_buckets.items()
    }
    monthly_summary = {
        m_key: _summarize_bucket(monthly_buckets[m_key])
        for m_key in sorted(monthly_buckets.keys())
    }

    # 6) 逐折 5 模型共同交集指標（expanding_rolling_origin_folds）
    fold_summaries: list[dict[str, Any]] = []
    for fold_idx, fold in enumerate(folds):
        f_start: datetime = fold["start_dt"]
        f_end: datetime = fold["end_dt"]
        f_all_val = [s for s in val_samples if f_start <= s["_target_dt"] <= f_end]
        f_common = [
            s for s in f_all_val if all(s["target_at_utc"] in preds_by_model[m] for m in ALL_COMPARED_MODELS)
        ]
        f_bucket = _summarize_bucket(f_common)
        ml_fold_meta = {
            m: {
                "train_target_start_utc": selected_cv[m]["fold_records"][fold_idx]["train_target_start_utc"],
                "train_target_end_utc": selected_cv[m]["fold_records"][fold_idx]["train_target_end_utc"],
                "n_train_samples": selected_cv[m]["fold_records"][fold_idx]["n_train_samples"],
                "fit_duration_sec": selected_cv[m]["fold_records"][fold_idx]["fit_duration_sec"],
                "retrained_per_fold": True,
            }
            for m in ML_MODELS
        }
        fold_summaries.append({
            "fold_index": fold["fold_index"],
            "timeline_hours": fold["timeline_hours"],
            "start_utc": fold["start_utc"],
            "end_utc": fold["end_utc"],
            "start_local": fold["start_local"],
            "end_local": fold["end_local"],
            "n_eligible": len(f_all_val),
            "n_matched_all_models": f_bucket["n_matched"],
            "matched_models": f_bucket["models"],
            "ml_fold_training": ml_fold_meta,
        })

    # 7) 依全五模型共同交集 MAE 選出本時距最佳 ML 模型（僅依 Validation，絕不用 Test）
    valid_ml_common = [
        m for m in ML_MODELS if all_matched_models[m]["mae_ug_m3"] is not None
    ]
    if valid_ml_common:
        best_ml_model = min(
            valid_ml_common,
            key=lambda m: (
                all_matched_models[m]["mae_ug_m3"],
                all_matched_models[m]["rmse_ug_m3"],
                ML_MODELS.index(m),
            ),
        )
    else:
        best_ml_model = ML_MODELS[0]

    # 8) Train in-sample fit diagnostic（僅供過擬合診斷，明確標示非泛化表現）
    train_eligible = [s for s in train_samples if s["feature_availability"]["eligible_for_ml"]]
    train_diagnostic: dict[str, Any] = {
        "diagnostic_role": "in_sample_train_fit_only_not_generalization",
        "n_train_eligible": len(train_samples),
        "n_train_ml_eligible": len(train_eligible),
        "models": {},
    }
    if len(train_eligible) >= 2:
        X_tr_only, y_tr_only = _extract_xy(train_eligible)
        for model_name in ML_MODELS:
            pipe = build_ml_pipeline(
                model_name,
                selected_cv[model_name]["hyperparameters"],
                random_seed=random_seed,
                n_jobs=n_jobs,
            )
            t0 = time.perf_counter()
            pipe.fit(X_tr_only, y_tr_only)
            fit_s = time.perf_counter() - t0
            tr_preds = _predict_non_negative(pipe, X_tr_only)
            train_diagnostic["models"][model_name] = {
                **compute_regression_metrics(y_tr_only.tolist(), tr_preds.tolist()),
                "fit_duration_sec": round(fit_s, 4),
            }

    # 9) 若需輸出可供 W4/W5 使用之版本化模型，以 train+validation（嚴格排除 Test）重擬合選定超參數
    fitted_artifacts: dict[str, dict[str, Any]] = {}
    if fit_final_models:
        dev_eligible = [s for s in all_dev_samples if s["feature_availability"]["eligible_for_ml"]]
        if len(dev_eligible) >= 2:
            X_dev, y_dev = _extract_xy(dev_eligible)
            for model_name in ML_MODELS:
                pipe = build_ml_pipeline(
                    model_name,
                    selected_cv[model_name]["hyperparameters"],
                    random_seed=random_seed,
                    n_jobs=n_jobs,
                )
                t0 = time.perf_counter()
                pipe.fit(X_dev, y_dev)
                fit_s = time.perf_counter() - t0
                fitted_artifacts[model_name] = {
                    "pipeline": pipe,
                    "hyperparameters": dict(selected_cv[model_name]["hyperparameters"]),
                    "fit_duration_sec": round(fit_s, 4),
                    "n_fit_samples": len(dev_eligible),
                    "fit_target_start_utc": dev_eligible[0]["target_at_utc"],
                    "fit_target_end_utc": dev_eligible[-1]["target_at_utc"],
                    "val_matched_mae_ug_m3": all_matched_models[model_name]["mae_ug_m3"],
                    "val_matched_rmse_ug_m3": all_matched_models[model_name]["rmse_ug_m3"],
                    "val_skill_mae": all_matched_models[model_name]["skill_mae"],
                }

    horizon_report = {
        "horizon_h": horizon_h,
        "validation_timeline_hours": val_timeline_hours,
        "n_eligible": n_val_eligible,
        "n_target_unavailable": val_timeline_hours - n_val_eligible,
        "selected_best_ml_model": best_ml_model,
        "validation_selection_note": (
            "Hyperparameters are selected by minimizing 5-fold expanding-window validation MAE; "
            "reported validation metrics reflect post-selection validation performance (optimism bias possible) "
            "and are NOT an unbiased final holdout estimate."
        ),
        "models": per_model_results,
        "pairwise_vs_persistence": pairwise_vs_persistence,
        "all_models_matched_comparison": {
            "n_eligible": n_val_eligible,
            "n_matched": n_common,
            "n_unmatched_within_eligible": n_val_eligible - n_common,
            "models": all_matched_models,
        },
        "regime_breakdown_matched": {
            "threshold_ug_m3": ELEVATED_PM25_THRESHOLD_UG_M3,
            "threshold_note": "Analysis stratification threshold only; NOT a medical safety standard.",
            **regime_summary,
        },
        "monthly_breakdown_matched": monthly_summary,
        "expanding_rolling_origin_folds": fold_summaries,
        "candidate_search_results": candidate_summaries,
        "top_failure_cases": top_failures,
        "train_in_sample_diagnostic": train_diagnostic,
    }
    return horizon_report, fitted_artifacts


def evaluate_station_ml(
    rows: Sequence[Mapping[str, Any]],
    *,
    horizons: Sequence[int] = ALLOWED_HORIZONS,
    train_ratio: float = 0.70,
    val_ratio: float = 0.15,
    test_ratio: float = 0.15,
    rolling_folds: int = 5,
    duplicate_log: Sequence[Mapping[str, Any]] | None = None,
    max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
    random_seed: int = DEFAULT_RANDOM_SEED,
    n_jobs: int = 1,
    fast_grid: bool = False,
    min_valid_history_24h: int = DEFAULT_MIN_VALID_HISTORY_24H,
    fit_final_models: bool = False,
) -> tuple[dict[str, Any], dict[str, dict[int, dict[str, dict[str, Any]]]]]:
    """對輸入逐時 PM2.5 紀錄分站執行 W3 三模型（Ridge／RF／XGBoost）與兩 Baseline 之無洩漏驗證。

    重要：本函式嚴格排除 Test 區間（物理截斷至 val_end_utc），絕不將 Test 用於 W3 訓練、調參或評分。
    """
    for h in horizons:
        if h not in ALLOWED_HORIZONS:
            raise ValueError(f"不支援的預測時距：{h}（僅允許 {ALLOWED_HORIZONS}）")
    max_pm25 = validate_max_valid_pm25(max_valid_pm25_ug_m3)
    by_station, station_names, by_station_rows = index_station_series(rows)
    grids = get_hyperparameter_grids(fast_grid=fast_grid)

    station_reports: list[dict[str, Any]] = []
    all_fitted_models: dict[str, dict[int, dict[str, dict[str, Any]]]] = {}

    for sid in sorted(by_station.keys(), key=lambda x: (0, int(x)) if x.isdigit() else (1, x)):
        series = by_station[sid]
        dts = sorted(series.keys())
        first_utc, last_utc = dts[0], dts[-1]

        splits_internal = compute_chronological_splits(
            first_utc,
            last_utc,
            train_ratio=train_ratio,
            val_ratio=val_ratio,
            test_ratio=test_ratio,
        )
        train_start = splits_internal["train"]["_start_dt"]
        train_end = splits_internal["train"]["_end_dt"]
        val_start = splits_internal["validation"]["_start_dt"]
        val_end = splits_internal["validation"]["_end_dt"]

        # 物理隔離 Test 區間：整個 ML 特徵工程、5 折重擬合與模型輸出均不可接觸 > val_end 的資料
        dev_series = {dt: rec for dt, rec in series.items() if dt <= val_end}
        folds = _compute_validation_folds(val_start, val_end, rolling_folds=rolling_folds)

        val_by_horizon: dict[str, Any] = {}
        station_fitted: dict[int, dict[str, dict[str, Any]]] = {}
        for h in horizons:
            h_rep, h_fitted = _evaluate_horizon_for_station(
                dev_series,
                station_id=sid,
                train_start=train_start,
                train_end=train_end,
                val_start=val_start,
                val_end=val_end,
                horizon_h=h,
                folds=folds,
                grids=grids,
                random_seed=random_seed,
                n_jobs=n_jobs,
                min_valid_history_24h=min_valid_history_24h,
                fit_final_models=fit_final_models,
            )
            val_by_horizon[f"{h}h"] = h_rep
            if fit_final_models:
                station_fitted[h] = h_fitted

        if fit_final_models:
            all_fitted_models[sid] = station_fitted

        splits_public = {
            name: {k: v for k, v in sp.items() if not k.startswith("_")}
            for name, sp in splits_internal.items()
        }
        st_dup_log = [dict(d) for d in (duplicate_log or []) if str(d.get("station_id")) == sid]
        st_quality = quality_summary(by_station_rows[sid])
        st_month_report = station_month_quality_report(
            by_station_rows[sid],
            duplicate_log=st_dup_log,
            max_valid_pm25_ug_m3=max_pm25,
        )
        canonical_sha = compute_canonical_series_sha256(by_station_rows[sid])

        station_reports.append({
            "station_id": sid,
            "station_name": station_names.get(sid),
            "backtest_mode": "reconstructed_from_observed_at",
            "test_split_unsealed": False,
            "canonical_series_sha256": canonical_sha,
            "data_window": {
                "first_observed_at_utc": first_utc.isoformat(),
                "last_observed_at_utc": last_utc.isoformat(),
                "first_observed_at_local": first_utc.astimezone(TW).isoformat(),
                "last_observed_at_local": last_utc.astimezone(TW).isoformat(),
                "total_timeline_hours": int((last_utc - first_utc).total_seconds() // 3600) + 1,
            },
            "quality_summary": st_quality,
            "station_month_summary": st_month_report["stations"][0],
            "splits": splits_public,
            "metrics_by_split": {
                "validation": val_by_horizon,
                "test": {
                    "status": "sealed_not_evaluated",
                    "reason": (
                        "W3 development strictly seals the Test split and never uses W2 disclosed Test "
                        "results for model selection. Final Test evaluation requires explicit project owner authorization."
                    ),
                },
            },
        })

    evaluation = {
        "schema_version": W3_SCHEMA_VERSION,
        "backtest_mode": "reconstructed_from_observed_at",
        "evaluation_phase": "w3_development_validation_only",
        "test_split_unsealed": False,
        "validation_protocol": "expanding_window_rolling_origin_retraining",
        "split_config": {
            "split_by": "target_observed_at_utc",
            "train_ratio": train_ratio,
            "val_ratio": val_ratio,
            "test_ratio": test_ratio,
            "rolling_origin_folds": rolling_folds,
            "test_evaluation_policy": "sealed_no_test_in_w3_development",
        },
        "horizons": list(horizons),
        "compared_models": list(ALL_COMPARED_MODELS),
        "ml_models": list(ML_MODELS),
        "random_seed": random_seed,
        "fast_grid": bool(fast_grid),
        "prediction_postprocessing": "physical_non_negative_clip_at_0_ug_m3",
        "feature_schema": get_feature_schema(),
        "qc_thresholds": {
            "min_valid_pm25_ug_m3": 0.0,
            "max_valid_pm25_ug_m3": max_pm25,
            "threshold_type": "configurable_qc_heuristic",
        },
        "stations": station_reports,
    }
    return evaluation, all_fitted_models


def save_model_bundle(
    bundle_dir: Path,
    *,
    evaluation: Mapping[str, Any],
    fitted_models: Mapping[str, Mapping[int, Mapping[str, Mapping[str, Any]]]],
    provenances: Sequence[Mapping[str, Any]],
    split_manifest_sha256: str | None,
    qc_options: Mapping[str, Any],
) -> dict[str, Any]:
    """將訓練完成之 W3 模型管線、驗證誤差參考與 SHA256 清單儲存至本機目錄（供 W4/W5 載入）。"""
    bundle_dir.mkdir(parents=True, exist_ok=True)
    git_sha = _git_head_sha() or "nogit"
    short_git = git_sha[:8]
    short_man = (split_manifest_sha256 or "nomanifest")[:8]
    model_version = f"w3-v1-{short_git}-{short_man}"

    stations_manifest: dict[str, Any] = {}
    for st in evaluation.get("stations", []):
        sid = str(st["station_id"])
        st_fitted = fitted_models.get(sid, {})
        horizons_meta: dict[str, Any] = {}
        selected_by_h: dict[str, str] = {}

        for h in evaluation.get("horizons", []):
            h_key = f"{h}h"
            h_val = st["metrics_by_split"]["validation"][h_key]
            selected_by_h[h_key] = h_val["selected_best_ml_model"]
            models_meta: dict[str, Any] = {}

            for model_name, art in st_fitted.get(h, {}).items():
                filename = f"station_{sid}_{h}h_{model_name}.joblib"
                fpath = bundle_dir / filename
                joblib.dump(art["pipeline"], fpath, compress=3)
                file_sha = hashlib.sha256(fpath.read_bytes()).hexdigest()
                models_meta[model_name] = {
                    "file": filename,
                    "sha256": file_sha,
                    "hyperparameters": art["hyperparameters"],
                    "fit_duration_sec": art["fit_duration_sec"],
                    "n_fit_samples": art["n_fit_samples"],
                    "fit_target_start_utc": art["fit_target_start_utc"],
                    "fit_target_end_utc": art["fit_target_end_utc"],
                    "fit_window_role": "train_plus_validation_excluding_test",
                    "test_excluded": True,
                    "validation_error_reference": {
                        "mae_ug_m3": art["val_matched_mae_ug_m3"],
                        "rmse_ug_m3": art["val_matched_rmse_ug_m3"],
                        "skill_mae_vs_persistence": art["val_skill_mae"],
                    },
                }
            horizons_meta[h_key] = {
                "horizon_h": h,
                "selected_best_ml_model": selected_by_h[h_key],
                "models": models_meta,
            }

        stations_manifest[sid] = {
            "station_id": sid,
            "station_name": st.get("station_name"),
            "canonical_series_sha256": st["canonical_series_sha256"],
            "selected_models_by_horizon": selected_by_h,
            "horizons": horizons_meta,
        }

    origin_summary = summarize_data_origin(provenances)
    bundle_manifest = {
        "artifact_schema_version": MODEL_BUNDLE_SCHEMA_VERSION,
        "model_version": model_version,
        "created_at_utc": datetime.now(UTC).isoformat(),
        "git_head_sha": git_sha,
        "runtime_versions": get_runtime_versions(),
        "random_seed": evaluation["random_seed"],
        "feature_schema": evaluation["feature_schema"],
        "prediction_postprocessing": evaluation["prediction_postprocessing"],
        "split_manifest_sha256": split_manifest_sha256,
        "source_sha256s": sorted(str(p.get("sha256") or "") for p in provenances),
        "data_origin": origin_summary["data_origin"],
        "snapshot_integrity_verified": origin_summary["snapshot_integrity_verified"],
        "official_origin_independently_verified": origin_summary["official_origin_independently_verified"],
        "official_origin_evidence": origin_summary["official_origin_evidence"],
        "qc_options": dict(qc_options),
        "trust_boundary_note": (
            "Internal trusted AirGuard model artifact only; verify bundle_manifest.json SHA256 before loading "
            "and never deserialize untrusted third-party pickle/joblib files."
        ),
        "stations": stations_manifest,
    }
    manifest_path = bundle_dir / "bundle_manifest.json"
    manifest_path.write_text(
        json.dumps(bundle_manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    bundle_manifest_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    return {
        "bundle_dir": str(bundle_dir),
        "bundle_manifest": str(manifest_path),
        "bundle_manifest_sha256": bundle_manifest_sha,
        "model_version": model_version,
    }


def validate_inference_observations(
    station_id: str,
    origin_at_utc: datetime,
    observations: Sequence[Any],
    *,
    max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
) -> tuple[dict[datetime, dict[str, Any]], dict[str, Any], str | None, list[str]]:
    """依推論輸入契約（w3.inference_input.v1）驗證並正規化測站觀測資料。

    嚴格核對：
    - 僅保留 observed_at_utc <= origin_at_utc（物理隔離未來觀測並記錄忽略筆數）。
    - 拒絕重複時間戳、錯誤污染物（非 PM2.5）、非逐時平均窗（如 moving_avg_24h）、非法／缺失單位、
      非法 quality_flag，以及 quality_flag='ok' 但數值為 NaN／Inf／負數／超 QC 上限／非數字／bool。
    - 失敗時不拋出未捕捉例外，改回傳明確錯誤碼與稽核明細供安全降級。
    """
    max_pm25 = validate_max_valid_pm25(max_valid_pm25_ug_m3)
    origin_utc = _require_aware_utc(origin_at_utc, name="origin_at_utc")

    causal_series: dict[datetime, dict[str, Any]] = {}
    errors: list[str] = []
    first_error_code: str | None = None
    audit = {
        "contract_version": INFERENCE_INPUT_CONTRACT_VERSION,
        "total_records_received": len(observations),
        "station_records_matched": 0,
        "other_station_records_ignored": 0,
        "future_observations_ignored": 0,
        "valid_causal_records": 0,
        "missing_or_invalid_flag_records": 0,
        "max_valid_pm25_ug_m3": max_pm25,
    }

    def _fail(code: str, msg: str) -> None:
        nonlocal first_error_code
        if first_error_code is None:
            first_error_code = code
        errors.append(msg)

    for idx, rec in enumerate(observations):
        if not isinstance(rec, Mapping):
            _fail("invalid_observation_record", f"第 {idx} 筆觀測不是物件（Mapping）")
            continue

        rec_sid = str(rec.get("station_id") or "").strip()
        if rec_sid != station_id:
            audit["other_station_records_ignored"] += 1
            continue
        audit["station_records_matched"] += 1

        try:
            dt_utc = _timestamp(rec.get("observed_at_utc"))
        except (DataError, ValueError, TypeError) as exc:
            _fail("invalid_timestamp", f"第 {idx} 筆觀測時間戳不合法：{exc}")
            continue

        if dt_utc > origin_utc:
            audit["future_observations_ignored"] += 1
            continue

        if dt_utc in causal_series:
            _fail(
                "duplicate_observation_timestamp",
                f"測站 {station_id} 在 {dt_utc.isoformat()} 出現重複觀測時間戳，拒絕靜默覆蓋",
            )
            continue

        pollutant = str(rec.get("pollutant") or "").strip().upper().replace(" ", "")
        if pollutant not in ALLOWED_PM25_POLLUTANTS:
            _fail(
                "invalid_pollutant_schema",
                f"第 {idx} 筆觀測 pollutant={rec.get('pollutant')!r} 非 PM2.5，拒絕混用其他污染物或 AQI",
            )
            continue

        avg_window = str(rec.get("averaging_window") or "").strip().lower()
        if avg_window != "hourly":
            _fail(
                "invalid_averaging_window",
                f"第 {idx} 筆觀測 averaging_window={rec.get('averaging_window')!r} 非 hourly，拒絕混用移動平均窗",
            )
            continue

        raw_unit = rec.get("unit") if rec.get("unit") is not None else rec.get("itemunit")
        unit_clean = str(raw_unit or "").strip().replace(" ", "")
        if unit_clean not in VALID_PM25_UNITS:
            _fail(
                "invalid_unit",
                f"第 {idx} 筆觀測 unit={raw_unit!r} 缺失或非 μg/m³，拒絕自動換算",
            )
            continue

        flag = str(rec.get("quality_flag") or "").strip().lower()
        if flag not in ALLOWED_QUALITY_FLAGS:
            _fail(
                "invalid_quality_flag",
                f"第 {idx} 筆觀測 quality_flag={rec.get('quality_flag')!r} 不合法（允許 ok/missing/invalid）",
            )
            continue

        raw_val = rec.get("value_ug_m3")
        if flag == "ok":
            if isinstance(raw_val, bool) or raw_val is None:
                _fail(
                    "invalid_observation_value",
                    f"第 {idx} 筆觀測 quality_flag='ok' 但 value_ug_m3={raw_val!r} 無效",
                )
                continue
            try:
                num_val = float(raw_val)
            except (ValueError, TypeError):
                _fail(
                    "invalid_observation_value",
                    f"第 {idx} 筆觀測 quality_flag='ok' 但 value_ug_m3={raw_val!r} 無法解析為數值",
                )
                continue
            if not math.isfinite(num_val) or num_val < 0.0:
                _fail(
                    "invalid_observation_value",
                    f"第 {idx} 筆觀測 quality_flag='ok' 但 value_ug_m3={raw_val!r} 為負數或非有限值",
                )
                continue
            if max_pm25 is not None and num_val > max_pm25:
                _fail(
                    "invalid_observation_value",
                    f"第 {idx} 筆觀測 value_ug_m3={num_val} 超出 QC 上限 {max_pm25} μg/m³",
                )
                continue
            norm_val: float | None = num_val
            audit["valid_causal_records"] += 1
        else:
            norm_val = None
            audit["missing_or_invalid_flag_records"] += 1

        causal_series[dt_utc] = {
            "station_id": station_id,
            "pollutant": "PM2.5",
            "unit": "μg/m³",
            "averaging_window": "hourly",
            "quality_flag": flag,
            "value_ug_m3": norm_val,
            "observed_at_utc": dt_utc.isoformat(),
        }

    audit["validation_error_count"] = len(errors)
    return causal_series, audit, first_error_code, errors


def export_selected_model_bundle(
    source_bundle_dir: Path | str,
    output_bundle_dir: Path | str,
    *,
    expected_source_manifest_sha256: str | None = None,
) -> dict[str, Any]:
    """自既有完整 W3 模型封包匯出僅含各站×時距最佳模型（selected_best_ml_model）的受控精簡封包。

    - 複製前逐一核對原始 bundle_manifest.json 與各最佳 `.joblib` 檔案之 SHA256 與 test_excluded=true。
    - 輸出新版精簡 `bundle_manifest.json`（標記 `bundle_scope="selected_best_only"` 與 `parent_bundle_manifest_sha256`），
      供 `PM25ForecastService.load()` 與 `scripts/w6c_model_preflight.py` 直接驗簽載入。
    - 嚴格不重訓模型、不修改原始封包、不觸碰 W2/W3 Frozen Split 與密封 Test。
    """
    src_base = Path(source_bundle_dir).resolve()
    src_manifest_path = src_base / "bundle_manifest.json"
    if not src_manifest_path.is_file():
        raise ModelCompatibilityError(f"找不到原始模型封包清單：{src_manifest_path}")

    raw_bytes = src_manifest_path.read_bytes()
    parent_sha = hashlib.sha256(raw_bytes).hexdigest()
    if expected_source_manifest_sha256:
        exp_sha = expected_source_manifest_sha256.strip().lower()
        if parent_sha != exp_sha:
            raise ModelCompatibilityError(
                f"原始 bundle_manifest.json SHA256 不符（預期 {exp_sha}，實得 {parent_sha}）"
            )

    manifest = json.loads(raw_bytes.decode("utf-8-sig"))
    if manifest.get("artifact_schema_version") != MODEL_BUNDLE_SCHEMA_VERSION:
        raise ModelCompatibilityError("原始模型封包 schema 版本不相容")
    feat_schema = manifest.get("feature_schema") or {}
    if feat_schema.get("feature_schema_version") != FEATURE_SCHEMA_VERSION or list(
        feat_schema.get("feature_names") or []
    ) != list(FEATURE_NAMES):
        raise ModelCompatibilityError("原始模型封包特徵規格不相容")

    stations = manifest.get("stations")
    if not isinstance(stations, Mapping) or not stations:
        raise ModelCompatibilityError("原始模型封包缺少 stations 定義")

    dst_base = Path(output_bundle_dir).resolve()
    dst_base.mkdir(parents=True, exist_ok=True)

    selected_stations: dict[str, Any] = {}
    copied_count = 0
    for sid, st_meta in stations.items():
        new_horizons: dict[str, Any] = {}
        selected_by_h: dict[str, str] = {}
        for h_key, h_meta in (st_meta.get("horizons") or {}).items():
            best_name = str(h_meta.get("selected_best_ml_model") or "").strip()
            models_map = h_meta.get("models") or {}
            if not best_name or best_name not in models_map:
                raise ModelCompatibilityError(f"測站 {sid}/{h_key} 缺少最佳模型 {best_name!r} 定義")
            m_meta = dict(models_map[best_name])
            if (
                m_meta.get("fit_window_role") != "train_plus_validation_excluding_test"
                or m_meta.get("test_excluded") is not True
            ):
                raise ModelCompatibilityError(f"測站 {sid}/{h_key}/{best_name} 未符合 Test 排除契約")
            rel_file = str(m_meta.get("file") or "").strip()
            exp_file_sha = str(m_meta.get("sha256") or "").strip().lower()
            if not rel_file or not exp_file_sha:
                raise ModelCompatibilityError(f"測站 {sid}/{h_key}/{best_name} 缺少 file 或 sha256")
            src_file = (src_base / rel_file).resolve()
            if src_file.parent != src_base or not src_file.is_file():
                raise ModelCompatibilityError(f"最佳模型檔案不存在或路徑不合法：{rel_file}")
            file_bytes = src_file.read_bytes()
            actual_file_sha = hashlib.sha256(file_bytes).hexdigest()
            if actual_file_sha != exp_file_sha:
                raise ModelCompatibilityError(
                    f"最佳模型檔案 {rel_file} SHA256 不符（預期 {exp_file_sha}，實得 {actual_file_sha}）"
                )
            (dst_base / rel_file).write_bytes(file_bytes)
            copied_count += 1
            selected_by_h[h_key] = best_name
            new_horizons[h_key] = {
                "horizon_h": int(h_meta["horizon_h"]),
                "selected_best_ml_model": best_name,
                "models": {best_name: m_meta},
            }

        selected_stations[str(sid)] = {
            "station_id": str(sid),
            "station_name": st_meta.get("station_name"),
            "canonical_series_sha256": st_meta.get("canonical_series_sha256"),
            "selected_models_by_horizon": selected_by_h,
            "horizons": new_horizons,
        }

    minimal_manifest = dict(manifest)
    minimal_manifest["bundle_scope"] = "selected_best_only"
    minimal_manifest["parent_bundle_manifest_sha256"] = parent_sha
    minimal_manifest["selected_model_count"] = copied_count
    minimal_manifest["stations"] = selected_stations

    dst_manifest_path = dst_base / "bundle_manifest.json"
    dst_manifest_path.write_text(
        json.dumps(minimal_manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    dst_manifest_sha = hashlib.sha256(dst_manifest_path.read_bytes()).hexdigest()
    return {
        "bundle_dir": str(dst_base),
        "bundle_manifest": str(dst_manifest_path),
        "bundle_manifest_sha256": dst_manifest_sha,
        "parent_bundle_manifest_sha256": parent_sha,
        "model_version": manifest.get("model_version"),
        "selected_model_count": copied_count,
    }


class PM25ForecastService:
    """W3／W4／W5 共用之版本化 PM2.5 1／3／6h 推論服務。

    - 載入前強制驗證 bundle_manifest.json（可鎖定 expected_manifest_sha256）、特徵規格與每個 .joblib 檔案 SHA256（僅限內部受信任產物）。
    - 支援完整封包與 `selected_only=True`（或 `bundle_scope="selected_best_only"` 精簡封包），僅載入各站×時距選定最佳模型並保留完整 SHA256 與契約檢核。
    - 推論時依 w3.inference_input.v1 契約強制校驗污染物、單位、hourly 平均窗、品質旗標、QC 門檻、重複時間與新鮮度。
    - 資料過期、稀疏、契約錯誤、缺測站模型或超時距時明確回傳 unavailable 與原因，絕不捏造數值。
    - 缺少 lag_0h 但仍在允許延遲門檻內時，明確揭露最新有效觀測時間、延遲時數與未單獨實測之誤差風險。
    """

    def __init__(
        self,
        manifest: Mapping[str, Any],
        pipelines: Mapping[tuple[str, int, str], Pipeline],
        *,
        bundle_manifest_sha256: str | None = None,
        selected_only_loaded: bool = False,
    ) -> None:
        self.manifest = dict(manifest)
        self._pipelines = dict(pipelines)
        self.bundle_manifest_sha256 = bundle_manifest_sha256
        self.selected_only_loaded = selected_only_loaded

    @classmethod
    def load(
        cls,
        bundle_dir: Path | str,
        *,
        selected_only: bool = False,
        expected_manifest_sha256: str | None = None,
    ) -> "PM25ForecastService":
        base = Path(bundle_dir).resolve()
        manifest_path = base / "bundle_manifest.json"
        if not manifest_path.is_file():
            raise ModelCompatibilityError(f"找不到模型封包清單：{manifest_path}")

        manifest_bytes = manifest_path.read_bytes()
        actual_manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
        if expected_manifest_sha256 is not None:
            exp_msha = str(expected_manifest_sha256).strip().lower()
            if not exp_msha or actual_manifest_sha != exp_msha:
                raise ModelCompatibilityError(
                    f"bundle_manifest.json SHA256 與核准鎖定值不符（預期 {exp_msha}，實得 {actual_manifest_sha}）"
                )

        manifest = json.loads(manifest_bytes.decode("utf-8-sig"))
        if manifest.get("artifact_schema_version") != MODEL_BUNDLE_SCHEMA_VERSION:
            raise ModelCompatibilityError(
                f"模型封包 schema 版本不相容（預期 {MODEL_BUNDLE_SCHEMA_VERSION}，實得 {manifest.get('artifact_schema_version')}）"
            )
        feat_schema = manifest.get("feature_schema") or {}
        if feat_schema.get("feature_schema_version") != FEATURE_SCHEMA_VERSION:
            raise ModelCompatibilityError(
                f"特徵規格版本不相容（預期 {FEATURE_SCHEMA_VERSION}，實得 {feat_schema.get('feature_schema_version')}）"
            )
        if list(feat_schema.get("feature_names") or []) != list(FEATURE_NAMES):
            raise ModelCompatibilityError("模型封包特徵欄位順序或名稱與目前程式不相容")

        effective_selected_only = bool(selected_only) or (manifest.get("bundle_scope") == "selected_best_only")
        pipelines: dict[tuple[str, int, str], Pipeline] = {}
        stations = manifest.get("stations")
        if not isinstance(stations, Mapping) or not stations:
            raise ModelCompatibilityError("模型封包缺少 stations 定義")

        for sid, st_meta in stations.items():
            for h_key, h_meta in (st_meta.get("horizons") or {}).items():
                h_val = int(h_meta["horizon_h"])
                models_map = h_meta.get("models") or {}
                best_name = str(h_meta.get("selected_best_ml_model") or "").strip()
                if not best_name or best_name not in models_map:
                    raise ModelCompatibilityError(f"測站 {sid}/{h_key} 缺少最佳模型 {best_name!r} 定義")

                target_items = (
                    [(best_name, models_map[best_name])]
                    if effective_selected_only
                    else list(models_map.items())
                )
                for model_name, m_meta in target_items:
                    if (
                        m_meta.get("fit_window_role") != "train_plus_validation_excluding_test"
                        or m_meta.get("test_excluded") is not True
                    ):
                        raise ModelCompatibilityError(
                            f"模型 {sid}/{h_key}/{model_name} 未符合 Train+Validation 排除 Test 契約"
                        )
                    rel_file = m_meta.get("file")
                    expected_sha = m_meta.get("sha256")
                    if not rel_file or not expected_sha:
                        raise ModelCompatibilityError(f"模型項目缺少 file 或 sha256：{sid}/{h_key}/{model_name}")
                    fpath = (base / rel_file).resolve()
                    if fpath.parent != base or not fpath.is_file():
                        raise ModelCompatibilityError(f"模型檔案不存在或路徑不合法：{rel_file}")
                    actual_sha = hashlib.sha256(fpath.read_bytes()).hexdigest()
                    if actual_sha != str(expected_sha).strip().lower():
                        raise ModelCompatibilityError(
                            f"模型檔案 {rel_file} SHA256 不符（預期 {expected_sha}，實得 {actual_sha}）"
                        )
                    pipelines[(str(sid), h_val, str(model_name))] = joblib.load(fpath)

        return cls(
            manifest=manifest,
            pipelines=pipelines,
            bundle_manifest_sha256=actual_manifest_sha,
            selected_only_loaded=effective_selected_only,
        )

    def predict(
        self,
        station_id: str,
        origin_at_utc: datetime,
        observations: Sequence[Any],
        *,
        horizons: Sequence[int] = ALLOWED_HORIZONS,
        model_name: str | None = None,
        max_observation_age_hours: int = DEFAULT_INFERENCE_MAX_OBSERVATION_AGE_HOURS,
        min_valid_history_24h: int = DEFAULT_INFERENCE_MIN_VALID_HISTORY_24H,
        max_valid_pm25_ug_m3: float | None = ...,  # type: ignore[assignment]
    ) -> dict[str, Any]:
        """於指定測站與 origin_at_utc 產生 1／3／6h PM2.5 預測與完整新鮮度／契約／誤差參考。"""
        sid = validate_station_id(station_id)
        origin_utc = _require_aware_utc(origin_at_utc, name="origin_at_utc")
        for h in horizons:
            if h not in ALLOWED_HORIZONS:
                raise ValueError(f"不支援的預測時距：{h}（僅允許 {ALLOWED_HORIZONS}）")
        if model_name is not None and model_name not in ML_MODELS:
            raise ValueError(f"不支援的 ML 模型：{model_name}（僅允許 {ML_MODELS}）")
        if (
            not isinstance(max_observation_age_hours, int)
            or isinstance(max_observation_age_hours, bool)
            or max_observation_age_hours < 0
            or max_observation_age_hours > 24
        ):
            raise ValueError("max_observation_age_hours 必須為介於 0 與 24 之間的整數")
        if (
            not isinstance(min_valid_history_24h, int)
            or isinstance(min_valid_history_24h, bool)
            or min_valid_history_24h < 1
            or min_valid_history_24h > 24
        ):
            raise ValueError("min_valid_history_24h 必須為介於 1 與 24 之間的整數")

        bundle_qc_max = (self.manifest.get("qc_options") or {}).get("max_valid_pm25_ug_m3", MAX_VALID_PM25_UG_M3)
        effective_max_pm25 = validate_max_valid_pm25(
            bundle_qc_max if max_valid_pm25_ug_m3 is ... else max_valid_pm25_ug_m3
        )

        st_meta = (self.manifest.get("stations") or {}).get(sid)
        if st_meta is None:
            return {
                "status": "unavailable",
                "reason": "station_model_not_available",
                "station_id": sid,
                "origin_at_utc": origin_utc.isoformat(),
                "origin_at_local": origin_utc.astimezone(TW).isoformat(),
                "model_version": self.manifest.get("model_version"),
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "inference_contract_version": INFERENCE_INPUT_CONTRACT_VERSION,
                "limitations": [f"測站 {sid} 尚未載入對應模型封包。"],
                "forecasts": [],
            }

        causal_series, input_audit, contract_error_code, validation_errors = validate_inference_observations(
            sid,
            origin_utc,
            observations,
            max_valid_pm25_ug_m3=effective_max_pm25,
        )
        if contract_error_code is not None:
            return {
                "status": "unavailable",
                "reason": contract_error_code,
                "station_id": sid,
                "station_name": st_meta.get("station_name"),
                "origin_at_utc": origin_utc.isoformat(),
                "origin_at_local": origin_utc.astimezone(TW).isoformat(),
                "model_version": self.manifest.get("model_version"),
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "inference_contract_version": INFERENCE_INPUT_CONTRACT_VERSION,
                "input_audit": input_audit,
                "validation_errors": validation_errors,
                "limitations": ["輸入觀測資料未通過推論資料契約驗證，已安全降級並拒絕輸出預測數值。"],
                "forecasts": [],
            }

        feat_vec, avail = extract_origin_features(
            causal_series,
            origin_utc,
            min_valid_history_24h=min_valid_history_24h,
        )
        obs_age = avail["observation_age_hours"]
        latest_valid_utc = avail["latest_valid_observed_at_utc"]
        latest_valid_local = avail["latest_valid_observed_at_local"]

        data_freshness: dict[str, Any] = {
            "latest_valid_observed_at_utc": latest_valid_utc,
            "latest_valid_observed_at_local": latest_valid_local,
            "observation_age_hours": obs_age,
            "max_observation_age_hours": max_observation_age_hours,
            "has_lag_0h": avail["has_lag_0h"],
            "valid_history_24h": avail["valid_history_24h"],
            "min_valid_history_24h": min_valid_history_24h,
        }

        if obs_age is None or latest_valid_utc is None:
            data_freshness["freshness_status"] = "no_recent_valid_observations"
            return {
                "status": "unavailable",
                "reason": "no_recent_valid_observations",
                "station_id": sid,
                "station_name": st_meta.get("station_name"),
                "origin_at_utc": origin_utc.isoformat(),
                "origin_at_local": origin_utc.astimezone(TW).isoformat(),
                "model_version": self.manifest.get("model_version"),
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "inference_contract_version": INFERENCE_INPUT_CONTRACT_VERSION,
                "input_audit": input_audit,
                "data_freshness": data_freshness,
                "feature_availability": avail,
                "limitations": ["過去 24 小時內無任何有效 PM2.5 觀測資料，無法提供可靠預測。"],
                "forecasts": [],
            }

        if obs_age > max_observation_age_hours:
            data_freshness["freshness_status"] = "stale"
            return {
                "status": "unavailable",
                "reason": "stale_observations",
                "station_id": sid,
                "station_name": st_meta.get("station_name"),
                "origin_at_utc": origin_utc.isoformat(),
                "origin_at_local": origin_utc.astimezone(TW).isoformat(),
                "model_version": self.manifest.get("model_version"),
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "inference_contract_version": INFERENCE_INPUT_CONTRACT_VERSION,
                "input_audit": input_audit,
                "data_freshness": data_freshness,
                "feature_availability": avail,
                "limitations": [
                    f"最新有效觀測（{latest_valid_local}）距預測起點已延遲 {obs_age} 小時，"
                    f"超過允許上限 {max_observation_age_hours} 小時；已拒絕將過期資料冒充即時推論。"
                ],
                "forecasts": [],
            }

        if not avail["eligible_for_ml"]:
            data_freshness["freshness_status"] = "sparse_history"
            return {
                "status": "unavailable",
                "reason": "insufficient_recent_history",
                "station_id": sid,
                "station_name": st_meta.get("station_name"),
                "origin_at_utc": origin_utc.isoformat(),
                "origin_at_local": origin_utc.astimezone(TW).isoformat(),
                "model_version": self.manifest.get("model_version"),
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "inference_contract_version": INFERENCE_INPUT_CONTRACT_VERSION,
                "input_audit": input_audit,
                "data_freshness": data_freshness,
                "feature_availability": avail,
                "limitations": [
                    f"過去 24 小時僅有 {avail['valid_history_24h']} 筆有效觀測，"
                    f"低於推論最低門檻 {min_valid_history_24h} 筆，已安全降級為不可用。"
                ],
                "forecasts": [],
            }

        limitations: list[str] = []
        freshness_warning: str | None = None
        if obs_age > 0:
            data_freshness["freshness_status"] = "delayed_missing_lag_0h"
            freshness_warning = (
                f"預測起點缺少當小時觀測（lag_0h 缺失），本次推論係以延遲 {obs_age} 小時之最新有效觀測"
                f"（{latest_valid_local}）為基準；缺少 lag_0h 情境之誤差尚未單獨實測，"
                "error_reference 僅反映 Validation 整體基準。"
            )
            limitations.append(freshness_warning)
        else:
            data_freshness["freshness_status"] = "current"

        X_in = np.asarray([feat_vec], dtype=np.float64)
        forecasts: list[dict[str, Any]] = []
        for h in horizons:
            h_key = f"{h}h"
            h_meta = (st_meta.get("horizons") or {}).get(h_key)
            chosen_model = model_name or (h_meta or {}).get("selected_best_ml_model")
            pipe = self._pipelines.get((sid, h, str(chosen_model)))
            target_utc = origin_utc + timedelta(hours=h)
            if pipe is None or h_meta is None:
                forecasts.append({
                    "station_id": sid,
                    "origin_at_utc": origin_utc.isoformat(),
                    "target_at_utc": target_utc.isoformat(),
                    "target_at_local": target_utc.astimezone(TW).isoformat(),
                    "horizon_h": h,
                    "status": "unavailable",
                    "reason": "horizon_model_not_available",
                    "pm25_ug_m3": None,
                    "unit": "μg/m³",
                })
                continue

            pred_val = float(_predict_non_negative(pipe, X_in)[0])
            m_meta = (h_meta.get("models") or {}).get(str(chosen_model), {})
            forecasts.append({
                "station_id": sid,
                "station_name": st_meta.get("station_name"),
                "origin_at_utc": origin_utc.isoformat(),
                "target_at_utc": target_utc.isoformat(),
                "target_at_local": target_utc.astimezone(TW).isoformat(),
                "horizon_h": h,
                "status": "ok",
                "pm25_ug_m3": round(pred_val, 4),
                "unit": "μg/m³",
                "model_name": str(chosen_model),
                "model_version": self.manifest.get("model_version"),
                "dataset_version": st_meta.get("canonical_series_sha256"),
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "latest_valid_observed_at_utc": latest_valid_utc,
                "observation_age_hours": obs_age,
                "freshness_warning": freshness_warning,
                "error_reference": m_meta.get("validation_error_reference"),
            })

        any_ok = any(f["status"] == "ok" for f in forecasts)
        return {
            "status": "ok" if any_ok else "unavailable",
            "reason": None if any_ok else "no_available_horizon_models",
            "station_id": sid,
            "station_name": st_meta.get("station_name"),
            "origin_at_utc": origin_utc.isoformat(),
            "origin_at_local": origin_utc.astimezone(TW).isoformat(),
            "model_version": self.manifest.get("model_version"),
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "inference_contract_version": INFERENCE_INPUT_CONTRACT_VERSION,
            "input_audit": input_audit,
            "data_freshness": data_freshness,
            "feature_availability": avail,
            "limitations": limitations,
            "forecasts": forecasts,
        }


def flatten_w3_metrics_to_csv_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """將 W3 Validation 評估結果攤平為 CSV 表格列（涵蓋自有覆蓋率與全五模型共同交集）。"""
    csv_rows: list[dict[str, Any]] = []
    for st in report.get("stations", []):
        sid = st["station_id"]
        sname = st.get("station_name") or ""
        val_block = st["metrics_by_split"]["validation"]
        for h_key, h_data in val_block.items():
            h_val = h_data["horizon_h"]
            for model_name in ALL_COMPARED_MODELS:
                m = h_data["models"][model_name]
                csv_rows.append({
                    "station_id": sid,
                    "station_name": sname,
                    "split": "validation",
                    "horizon_h": h_val,
                    "evaluation_scope": "all_available_for_model",
                    "model": model_name,
                    "n_eligible": m["n_eligible"],
                    "n_predicted": m["n_predicted"],
                    "n_missing": m["n_missing"],
                    "coverage_over_eligible": m["coverage_over_eligible"],
                    "mae_ug_m3": m["mae_ug_m3"],
                    "rmse_ug_m3": m["rmse_ug_m3"],
                    "bias_ug_m3": m["bias_ug_m3"],
                    "delta_mae_vs_persistence_ug_m3": None,
                    "skill_mae": None,
                    "skill_reason": "not_matched_scope",
                })
            am = h_data["all_models_matched_comparison"]
            for model_name in ALL_COMPARED_MODELS:
                m = am["models"][model_name]
                csv_rows.append({
                    "station_id": sid,
                    "station_name": sname,
                    "split": "validation",
                    "horizon_h": h_val,
                    "evaluation_scope": "all_5_models_matched",
                    "model": model_name,
                    "n_eligible": am["n_eligible"],
                    "n_predicted": am["n_matched"],
                    "n_missing": am["n_unmatched_within_eligible"],
                    "coverage_over_eligible": (
                        round(am["n_matched"] / am["n_eligible"], 6) if am["n_eligible"] else None
                    ),
                    "mae_ug_m3": m["mae_ug_m3"],
                    "rmse_ug_m3": m["rmse_ug_m3"],
                    "bias_ug_m3": m["bias_ug_m3"],
                    "delta_mae_vs_persistence_ug_m3": m["delta_mae_vs_persistence_ug_m3"],
                    "skill_mae": m["skill_mae"],
                    "skill_reason": m["skill_reason"],
                })
    return csv_rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AirGuard W3｜PM2.5 1/3/6h Ridge、Random Forest、XGBoost 無洩漏 5 折前向驗證工具"
    )
    parser.add_argument(
        "--input",
        type=Path,
        nargs="+",
        required=True,
        help="輸入一或多個 W1 AQX_P_13 原始快照目錄／manifest.json、JSON 或正規化 JSONL",
    )
    parser.add_argument("--station-id", type=str, help="篩選特定官方測站數字代碼（如 32）")
    parser.add_argument(
        "--source-kind",
        choices=list(ALLOWED_SOURCE_KINDS),
        default="auto",
        help="來源分類政策（預設 auto）",
    )
    parser.add_argument(
        "--on-duplicate",
        choices=sorted(ALLOWED_DUPLICATE_POLICIES),
        default="dedup_identical",
        help="AQX_P_13 同站同時刻重複紀錄處理策略（預設 dedup_identical，須與 Frozen Split Manifest 一致）",
    )
    parser.add_argument(
        "--max-pm25",
        type=float,
        default=MAX_VALID_PM25_UG_M3,
        help=f"PM2.5 可調整 QC 啟發式上限門檻（μg/m³，預設 {MAX_VALID_PM25_UG_M3}）",
    )
    parser.add_argument(
        "--disable-max-pm25",
        action="store_true",
        help="停用 PM2.5 上限 QC 啟發式裁切",
    )
    parser.add_argument(
        "--split-manifest",
        type=Path,
        help="既有的 W2 Frozen Split Manifest JSON（非合成資料強制要求提供並完整驗證 SHA／QC／切分）",
    )
    parser.add_argument("--train-ratio", type=float, default=0.70, help="訓練集時間比例（預設 0.70）")
    parser.add_argument("--val-ratio", type=float, default=0.15, help="驗證集時間比例（預設 0.15）")
    parser.add_argument("--test-ratio", type=float, default=0.15, help="測試集時間比例（預設 0.15）")
    parser.add_argument("--rolling-folds", type=int, default=5, help="Validation 擴張視窗前向重擬合折數（預設 5）")
    parser.add_argument("--seed", type=int, default=DEFAULT_RANDOM_SEED, help="固定隨機種子（預設 42）")
    parser.add_argument("--n-jobs", type=int, default=1, help="樹模型平行執行緒數（預設 1，以確保完全重現）")
    parser.add_argument("--fast-grid", action="store_true", help="使用精簡超參數格點（供 CI 合成資料測試）")
    parser.add_argument(
        "--save-models-dir",
        type=Path,
        help="將訓練完成之版本化模型與 bundle_manifest.json 輸出至此目錄（建議位於 models/ 或 experiments/outputs/）",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="輸出 w3_ml_report.json 與 w3_ml_metrics.csv 的目錄（建議位於 experiments/outputs/）",
    )
    args = parser.parse_args(argv)

    try:
        effective_max_pm25 = validate_max_valid_pm25(None if args.disable_max_pm25 else args.max_pm25)
        all_rows: list[dict[str, Any]] = []
        provenances: list[dict[str, Any]] = []
        all_dup_logs: list[dict[str, Any]] = []

        for path in args.input:
            rows, prov, dup_log = load_hourly_pm25_source(
                path,
                station_id=args.station_id,
                on_duplicate=args.on_duplicate,
                max_valid_pm25_ug_m3=effective_max_pm25,
                source_kind=args.source_kind,
            )
            all_rows.extend(rows)
            provenances.append(prov)
            all_dup_logs.extend(dup_log)

        origin_summary = summarize_data_origin(provenances)

        # 規則 1（無豁免）：任何具分頁 manifest 的原始快照（is_raw_snapshot=True），
        # 無論路徑是否名為 fixtures、manifest 是否自述 is_synthetic: true／data_origin: synthetic，
        # 一律強制提供並驗證既有 W2 Frozen Split Manifest（--split-manifest）。
        has_any_raw_snapshot = any(bool(p.get("is_raw_snapshot")) for p in provenances)
        if has_any_raw_snapshot and not args.split_manifest:
            raise ValueError(
                "原始快照輸入（具分頁 manifest）一律必須提供並驗證既有 W2 Frozen Split Manifest（--split-manifest），"
                "不允許透過路徑名稱、manifest 自述（is_synthetic／data_origin）或 --source-kind 豁免"
            )

        # 規則 2：僅非原始快照且資料本體含合成測試標記（payload_synthetic_marker=True）之 JSON/JSONL fixture
        # 允許免除 --split-manifest；單純將真實檔案放入 fixtures/ 目錄亦不得豁免。
        all_verified_synthetic_fixtures = bool(provenances) and all(
            (not bool(p.get("is_raw_snapshot")))
            and p.get("data_origin") == "synthetic"
            and bool(p.get("payload_synthetic_marker"))
            for p in provenances
        )
        if not all_verified_synthetic_fixtures and not args.split_manifest:
            raise ValueError(
                "非已核實之合成 JSON fixture 輸入執行 W3 必須提供既有 W2 Frozen Split Manifest（--split-manifest），"
                "禁止透過 --source-kind synthetic 或目錄命名繞過凍結切分驗證"
            )

        # 先核對 Frozen Split Manifest（驗證全部來源 SHA256、站點集合、canonical series SHA、QC 與 UTC 邊界）
        split_manifest_verification: dict[str, Any] | None = None
        split_manifest_sha256: str | None = None
        if args.split_manifest:
            if not args.split_manifest.is_file():
                raise DataError(f"找不到指定的 Frozen Split Manifest：{args.split_manifest}")
            manifest_bytes = args.split_manifest.read_bytes()
            split_manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
            locked_manifest = json.loads(manifest_bytes.decode("utf-8-sig"))
            precheck = evaluate_station_baselines(
                all_rows,
                train_ratio=args.train_ratio,
                val_ratio=args.val_ratio,
                test_ratio=args.test_ratio,
                rolling_folds=args.rolling_folds,
                duplicate_log=all_dup_logs,
                max_valid_pm25_ug_m3=effective_max_pm25,
                evaluate_test=False,
            )
            split_manifest_verification = verify_split_manifest(
                locked_manifest,
                precheck,
                provenances,
                on_duplicate=args.on_duplicate,
                max_valid_pm25_ug_m3=effective_max_pm25,
            )
            split_manifest_verification["manifest_path"] = str(args.split_manifest)
            split_manifest_verification["manifest_sha256"] = split_manifest_sha256

        t_start = time.perf_counter()
        evaluation, fitted_models = evaluate_station_ml(
            all_rows,
            train_ratio=args.train_ratio,
            val_ratio=args.val_ratio,
            test_ratio=args.test_ratio,
            rolling_folds=args.rolling_folds,
            duplicate_log=all_dup_logs,
            max_valid_pm25_ug_m3=effective_max_pm25,
            random_seed=args.seed,
            n_jobs=args.n_jobs,
            fast_grid=args.fast_grid,
            fit_final_models=bool(args.save_models_dir),
        )
        total_elapsed_sec = round(time.perf_counter() - t_start, 3)

        artifacts: dict[str, Any] = {}
        if args.save_models_dir:
            bundle_info = save_model_bundle(
                args.save_models_dir,
                evaluation=evaluation,
                fitted_models=fitted_models,
                provenances=provenances,
                split_manifest_sha256=split_manifest_sha256,
                qc_options={
                    "on_duplicate": args.on_duplicate,
                    "max_valid_pm25_ug_m3": effective_max_pm25,
                },
            )
            artifacts["model_bundle"] = bundle_info

        full_report: dict[str, Any] = {
            "data_origin": origin_summary["data_origin"],
            "snapshot_integrity_verified": origin_summary["snapshot_integrity_verified"],
            "official_origin_independently_verified": origin_summary["official_origin_independently_verified"],
            "official_origin_evidence": origin_summary["official_origin_evidence"],
            "experiment_metadata": {
                "stage": "W3_PM25_ML",
                "schema_version": W3_SCHEMA_VERSION,
                "generated_at_utc": datetime.now(UTC).isoformat(),
                "git_head_sha": _git_head_sha(),
                "runtime_versions": get_runtime_versions(),
                "total_elapsed_sec": total_elapsed_sec,
                "backtest_mode": "reconstructed_from_observed_at",
                "evaluation_phase": evaluation["evaluation_phase"],
                "test_split_unsealed": False,
                "parsing_options": {
                    "on_duplicate": args.on_duplicate,
                    "max_valid_pm25_ug_m3": effective_max_pm25,
                    "station_id": validate_station_id(args.station_id) if args.station_id else None,
                    "source_kind": args.source_kind,
                },
                "split_manifest_verification": split_manifest_verification,
                "inputs": [str(p) for p in args.input],
            },
            "data_provenance": provenances,
            **evaluation,
        }

        if args.output_dir:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            json_path = args.output_dir / "w3_ml_report.json"
            csv_path = args.output_dir / "w3_ml_metrics.csv"
            artifacts["report_json"] = str(json_path)
            artifacts["metrics_csv"] = str(csv_path)
            full_report["artifacts"] = artifacts
            json_path.write_text(
                json.dumps(full_report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                encoding="utf-8",
            )
            csv_rows = flatten_w3_metrics_to_csv_rows(full_report)
            fieldnames = [
                "station_id", "station_name", "split", "horizon_h", "evaluation_scope",
                "model", "n_eligible", "n_predicted", "n_missing", "coverage_over_eligible",
                "mae_ug_m3", "rmse_ug_m3", "bias_ug_m3", "delta_mae_vs_persistence_ug_m3",
                "skill_mae", "skill_reason",
            ]
            with csv_path.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(csv_rows)
        elif artifacts:
            full_report["artifacts"] = artifacts

        summary_stations = []
        for st in full_report["stations"]:
            val_summary = {}
            for h_key in ("1h", "3h", "6h"):
                h_data = st["metrics_by_split"]["validation"][h_key]
                am = h_data["all_models_matched_comparison"]
                val_summary[h_key] = {
                    "n_eligible": am["n_eligible"],
                    "n_matched": am["n_matched"],
                    "selected_best_ml_model": h_data["selected_best_ml_model"],
                    "mae_ug_m3": {m: am["models"][m]["mae_ug_m3"] for m in ALL_COMPARED_MODELS},
                    "skill_mae": {m: am["models"][m]["skill_mae"] for m in ALL_COMPARED_MODELS},
                }
            summary_stations.append({
                "station_id": st["station_id"],
                "station_name": st["station_name"],
                "validation_all_5_matched": val_summary,
                "test_split": st["metrics_by_split"]["test"],
            })

        summary = {
            "stage": "W3_PM25_ML",
            "data_origin": full_report["data_origin"],
            "snapshot_integrity_verified": full_report["snapshot_integrity_verified"],
            "official_origin_independently_verified": full_report["official_origin_independently_verified"],
            "official_origin_evidence": full_report["official_origin_evidence"],
            "evaluation_phase": full_report["evaluation_phase"],
            "test_split_unsealed": False,
            "total_elapsed_sec": total_elapsed_sec,
            "stations_evaluated": summary_stations,
            "artifacts": full_report.get("artifacts"),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError, DataError, DataLeakageError, ModelCompatibilityError, json.JSONDecodeError) as exc:
        print(f"W3 ML 驗證失敗：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
