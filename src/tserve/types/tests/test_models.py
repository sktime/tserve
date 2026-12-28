import re

import narwhals as nw
import pytest
from pydantic import ValidationError

from tserve.types._checks import _TABLE_SHAPE
from tserve.types._examples import (
    HEALTH_OK,
    HEALTH_UNHEALTHY,
    MODEL_INFO,
    MODELS_RESULT,
    PREDICT_REQUEST,
    PREDICT_RESULT,
    STATS_RESULT,
)
from tserve.types.models import (
    CoercedPredictRequest,
    CoercedPredictResponse,
    HealthResult,
    ModelInfo,
    ModelsResult,
    PredictRequest,
    PredictResponse,
    StatsResult,
)


def _df(**columns):
    return nw.from_dict(columns, backend="pyarrow")


def _request(**kwargs):
    payload = {
        "past": {"timestamp": ["2024-01-01"], "sales": [120]},
        "time": "timestamp",
        "target": ["sales"],
        "fh": 1,
        "model": "naive",
    }
    payload.update(kwargs)
    return PredictRequest.model_validate(payload)


def _response(**kwargs):
    payload = {
        "predictions": {"timestamp": ["2024-01-02"], "sales": [120.0]},
        "model": "naive",
        "request_id": "req-1",
    }
    payload.update(kwargs)
    return PredictResponse.model_validate(payload)


def _coerced_request(**kwargs):
    payload = {
        "past": _df(timestamp=["2024-01-01"], sales=[120]),
        "time": "timestamp",
        "target": ["sales"],
        "fh": 1,
        "model": "naive",
    }
    payload.update(kwargs)
    return CoercedPredictRequest.model_validate(payload)


def _coerced_response(**kwargs):
    payload = {
        "predictions": _df(timestamp=["2024-01-02"], sales=[120.0]),
        "model": "naive",
        "request_id": "req-1",
    }
    payload.update(kwargs)
    return CoercedPredictResponse.model_validate(payload)


@pytest.mark.parametrize(
    ("example", "model"),
    [
        (PREDICT_REQUEST, PredictRequest),
        (PREDICT_RESULT, PredictResponse),
        (HEALTH_OK, HealthResult),
        (HEALTH_UNHEALTHY, HealthResult),
        (MODEL_INFO, ModelInfo),
        (MODELS_RESULT, ModelsResult),
        (STATS_RESULT, StatsResult),
    ],
)
def test_example_validates_against_model(example, model):
    parsed = model.model_validate(example)
    assert isinstance(parsed, model)


def test_predict_request_keeps_optional_time_and_target_unconverted():
    request = _request(time=None, target="sales")

    assert request.time is None
    assert request.target == "sales"


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        pytest.param(
            {"past": 123},
            rf"past must be {re.escape(_TABLE_SHAPE)}, got int",
            id="past_not_a_frame",
        ),
        pytest.param(
            {"past": {"timestamp": "2024-01-01"}},
            r"past column values must be lists, got \{'timestamp': 'str'\}",
            id="past_invalid_dict",
        ),
        pytest.param(
            {"future": [1, 2]},
            rf"future must be {re.escape(_TABLE_SHAPE)}, got list",
            id="future_not_a_frame",
        ),
        pytest.param(
            {"static": {"store": "A"}},
            r"static column values must be lists, got \{'store': 'str'\}",
            id="static_invalid_dict",
        ),
        pytest.param(
            {"fh": 0},
            "Input should be greater than 0",
            id="fh_zero",
        ),
        pytest.param(
            {"fh": -1},
            "Input should be greater than 0",
            id="fh_negative",
        ),
        pytest.param(
            {
                "past": {
                    "columns": ["timestamp", "sales"],
                    "data": [["2024-01-01", 120], ["2024-01-02"]],
                }
            },
            r"past\['data'\] row 1 has 1 values, expected 2 for columns",
            id="past_row_length_mismatch",
        ),
        pytest.param(
            {
                "past": {
                    "columns": ["timestamp", "sales"],
                    "data": [["2024-01-01", 120]],
                    "index": [0],
                }
            },
            r"past has extra keys \['index'\]; use only 'columns' and 'data', "
            r"or a column-oriented dict",
            id="past_columns_data_extra_keys",
        ),
        pytest.param(
            {"past": {"timestamp": ["2024-01-01", "2024-01-02"], "sales": [120]}},
            r"past columns must have the same number of rows",
            id="past_unequal_column_lengths",
        ),
        pytest.param(
            {"quantiles": []},
            "quantiles cannot be empty",
            id="quantiles_empty",
        ),
        pytest.param(
            {"quantiles": [-0.5, 0.9]},
            r"quantiles must be in the open interval \(0, 1\), got -0.5",
            id="quantiles_negative",
        ),
        pytest.param(
            {"quantiles": [0.0]},
            r"quantiles must be in the open interval \(0, 1\), got 0.0",
            id="quantiles_zero",
        ),
        pytest.param(
            {"quantiles": [1.0]},
            r"quantiles must be in the open interval \(0, 1\), got 1.0",
            id="quantiles_one",
        ),
        pytest.param(
            {"quantiles": [1.5]},
            r"quantiles must be in the open interval \(0, 1\), got 1.5",
            id="quantiles_above_one",
        ),
        pytest.param(
            {"quantiles": [0.5, 0.5]},
            "quantiles must be unique, but found duplicates",
            id="quantiles_duplicate",
        ),
    ],
)
def test_predict_request_rejects(kwargs, match):
    with pytest.raises(ValidationError, match=match):
        _request(**kwargs)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        pytest.param(
            {"predictions": object()},
            rf"predictions must be {re.escape(_TABLE_SHAPE)}, got object",
            id="predictions_not_a_frame",
        ),
        pytest.param(
            {"quantiles": {"q": 0.5}},
            r"quantiles column values must be lists, got \{'q': 'float'\}",
            id="quantiles_invalid_dict",
        ),
    ],
)
def test_predict_response_rejects(kwargs, match):
    with pytest.raises(ValidationError, match=match):
        _response(**kwargs)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        pytest.param(
            {"time": "date"},
            r"past is missing columns: \['date'\] \(available:",
            id="past_missing_time_column",
        ),
        pytest.param(
            {"target": ["demand"]},
            r"past is missing columns: \['demand'\]",
            id="past_missing_target_column",
        ),
        pytest.param(
            {"future": _df(price=[8.99])},
            r"future is missing columns: \['timestamp'\]",
            id="future_missing_time_column",
        ),
        pytest.param(
            {"static": _df(store=["A", "B"])},
            "static must have exactly one row, got 2",
            id="static_multi_row",
        ),
        pytest.param(
            {"static": _df(store=[])},
            "static must have exactly one row, got 0",
            id="static_empty",
        ),
        pytest.param(
            {
                "past": _df(timestamp=["2024-01-01"], sales=[120], promo=[1]),
                "future": _df(timestamp=["2024-01-02"], promo=[0]),
                "static": _df(store=["A"], promo=[1]),
            },
            r"static reuses column name\(s\) \['promo'\]",
            id="static_reuses_covariate",
        ),
        pytest.param(
            {"static": _df(sales=[1])},
            r"static reuses column name\(s\) \['sales'\]",
            id="static_reuses_target",
        ),
        pytest.param(
            {"static": _df(timestamp=["2024-01-01"])},
            r"static reuses column name\(s\) \['timestamp'\]",
            id="static_reuses_time",
        ),
        pytest.param(
            {"target": []},
            "List should have at least 1 item",
            id="target_empty",
        ),
        pytest.param(
            {"target": ["sales", "sales"]},
            r"target repeats column\(s\) \['sales'\]",
            id="target_duplicate",
        ),
        pytest.param(
            {"target": ["timestamp", "sales"]},
            "target includes the time column 'timestamp'",
            id="target_includes_time",
        ),
        pytest.param(
            {"target": ["timestamp"]},
            "target includes the time column 'timestamp'",
            id="target_only_time",
        ),
        pytest.param(
            {"quantiles": []},
            "quantiles cannot be empty",
            id="quantiles_empty",
        ),
        pytest.param(
            {"quantiles": [-0.5]},
            r"quantiles must be in the open interval \(0, 1\), got -0.5",
            id="quantiles_negative",
        ),
        pytest.param(
            {"quantiles": [0.0]},
            r"quantiles must be in the open interval \(0, 1\), got 0.0",
            id="quantiles_zero",
        ),
        pytest.param(
            {"quantiles": [1.0]},
            r"quantiles must be in the open interval \(0, 1\), got 1.0",
            id="quantiles_one",
        ),
        pytest.param(
            {"quantiles": [1.5]},
            r"quantiles must be in the open interval \(0, 1\), got 1.5",
            id="quantiles_above_one",
        ),
        pytest.param(
            {"quantiles": [float("nan")]},
            r"quantiles must be in the open interval \(0, 1\), got nan",
            id="quantiles_nan",
        ),
        pytest.param(
            {"quantiles": [float("inf")]},
            r"quantiles must be in the open interval \(0, 1\), got inf",
            id="quantiles_inf",
        ),
        pytest.param(
            {"quantiles": [float("-inf")]},
            r"quantiles must be in the open interval \(0, 1\), got -inf",
            id="quantiles_negative_inf",
        ),
        pytest.param(
            {"quantiles": [0.5, 0.5]},
            "quantiles must be unique, but found duplicates",
            id="quantiles_duplicate",
        ),
    ],
)
def test_coerced_request_rejects(kwargs, match):
    with pytest.raises(ValidationError, match=match):
        _coerced_request(**kwargs)


def test_coerced_request_keeps_static_named_like_a_past_only_column():
    # A column without future values is never a covariate, so nothing is replaced.
    request = _coerced_request(
        past=_df(timestamp=["2024-01-01"], sales=[120], store=["A"]),
        target=["sales"],
        static=_df(store=["A"]),
    )

    assert request.static.columns == ["store"]


def test_coerced_request_keeps_distinct_target_columns():
    request = _coerced_request(
        past=_df(timestamp=["2024-01-01"], sales=[120], promo=[1]),
        target=["sales", "promo"],
    )

    assert request.target == ["sales", "promo"]


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        pytest.param(
            {"predictions": _df()},
            "predictions table has no columns",
            id="predictions_with_no_columns",
        ),
        pytest.param(
            {"quantiles": _df()},
            "quantiles table has no columns",
            id="quantiles_with_no_columns",
        ),
    ],
)
def test_coerced_response_rejects(kwargs, match):
    with pytest.raises(ValidationError, match=match):
        _coerced_response(**kwargs)


@pytest.mark.parametrize("factory", [_request, _coerced_request])
@pytest.mark.parametrize("quantiles", [None, [0.5], [0.1, 0.5, 0.9], [0.9, 0.1]])
def test_predict_requests_preserve_valid_quantiles(factory, quantiles):
    assert factory(quantiles=quantiles).quantiles == quantiles
