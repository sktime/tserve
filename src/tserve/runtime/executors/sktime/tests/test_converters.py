import narwhals as nw
import pandas as pd
import pyarrow as pa
import pytest

from tserve.runtime.executors.sktime.converters import from_request, to_response
from tserve.types.models import CoercedPredictRequest, CoercedPredictResponse


def _df(**columns):
    return nw.from_dict(columns, backend="pyarrow")


# A datetime index needs three regularly spaced rows for pandas to infer a
# frequency, which the forecasting horizon needs to place future timestamps.
_STAMPS = ["2024-01-01", "2024-01-02", "2024-01-03"]


def _request(**kwargs):
    payload = {
        "past": _df(timestamp=_STAMPS, sales=[120, 135, 128]),
        "time": "timestamp",
        "target": ["sales"],
        "fh": 1,
        "model": "naive",
    }
    payload.update(kwargs)
    return CoercedPredictRequest.model_validate(payload)


def test_from_request():
    y, X, X_future, fh, quantiles = from_request(_request())

    assert list(y.columns) == ["sales"]
    assert y.index.equals(pd.DatetimeIndex(_STAMPS, name="timestamp"))
    assert X is None
    assert X_future is None
    assert list(fh.to_pandas()) == [1]
    assert quantiles is None


def test_from_request_horizon_carries_past_frequency():
    """``fh`` needs the frequency; ``past.index[-1:]`` is too short to carry it."""
    _, _, _, fh, _ = from_request(_request())

    assert fh.freq == "D"


def test_from_request_static_broadcasts_over_inferred_future():
    _, X, X_future, _, _ = from_request(_request(fh=2, static=_df(store=["urban"])))

    assert X is not None
    assert X_future is not None
    assert list(X.columns) == ["store"]
    assert set(X["store"]) == {"urban"}
    assert X_future.index.equals(
        pd.DatetimeIndex(["2024-01-04", "2024-01-05"], name="timestamp")
    )


def test_from_request_keeps_integer_index():
    y, *_ = from_request(_request(past=_df(timestamp=[1, 2, 3], sales=[120, 135, 128])))

    assert y.index.equals(pd.Index([1, 2, 3], name="timestamp"))


def test_from_request_keeps_datetime_index():
    stamps = pd.to_datetime(_STAMPS)
    y, *_ = from_request(
        _request(past=_df(timestamp=stamps, sales=[120, 135, 128]), fh=1)
    )

    assert y.index.equals(pd.DatetimeIndex(stamps, name="timestamp"))


@pytest.mark.parametrize(
    ("past", "match"),
    [
        (_df(timestamp=["2024-01-01"], sales=[120]), "could not infer how far apart"),
        (
            _df(timestamp=["2024-01-01", "2024-01-05", "2024-01-19"], sales=[1, 2, 3]),
            "could not infer how far apart",
        ),
        (
            _df(timestamp=["2024-01-01", "2024-01-02", "2024-01-02"], sales=[1, 2, 3]),
            "duplicate timestamp",
        ),
        (
            _df(timestamp=["2024-01-03", "2024-01-01", "2024-01-02"], sales=[1, 2, 3]),
            "not sorted in increasing order",
        ),
        (
            _df(timestamp=["2024-01-01", "", "2024-01-03"], sales=[1, 2, 3]),
            "missing timestamp",
        ),
        (
            _df(timestamp=["not-a-date", "also-not", "nope"], sales=[1, 2, 3]),
            "could not be read as timestamps",
        ),
        (
            _df(timestamp=[1.0, 2.0, 3.0], sales=[1, 2, 3]),
            "floating-point",
        ),
        (
            _df(timestamp=[0.5, 1.5, 2.5], sales=[1, 2, 3]),
            "floating-point",
        ),
        (
            nw.from_native(
                pd.DataFrame(
                    {
                        "timestamp": pd.Series([1.0, 2.0, 3.0], dtype="Float64"),
                        "sales": [1, 2, 3],
                    }
                ),
                eager_only=True,
            ),
            "floating-point",
        ),
        (
            nw.from_native(
                pd.DataFrame(
                    {
                        "timestamp": pd.Series([1.0, 2.0, 3.0], dtype="object"),
                        "sales": [1, 2, 3],
                    }
                ),
                eager_only=True,
            ),
            "floating-point",
        ),
        (
            _df(timestamp=[1, 2, None], sales=[1, 2, 3]),
            "missing timestamp",
        ),
    ],
)
def test_from_request_rejects_unusable_time_index(past, match):
    with pytest.raises(ValueError, match=match):
        from_request(_request(past=past))


def _pandas_past(values, dtype=None):
    frame = pd.DataFrame(
        {"timestamp": pd.Series(values, dtype=dtype), "sales": [1, 2, 3]}
    )
    return nw.from_native(frame, eager_only=True)


def test_from_request_float_time_error_mentions_missing_values():
    """pandas stores integers with a gap as float64, so point at the gap."""
    with pytest.raises(ValueError, match="floating-point") as error:
        from_request(_request(past=_pandas_past([1, 2, None])))

    assert "1 missing value(s)" in str(error.value)


@pytest.mark.parametrize("dtype", ["object", "category"])
def test_from_request_reads_boxed_integer_time_index(dtype):
    y, *_ = from_request(_request(past=_pandas_past([1, 2, 3], dtype)))

    assert y.index.equals(pd.Index([1, 2, 3], name="timestamp"))
    assert y.index.dtype == "int64"


@pytest.mark.parametrize("dtype", ["object", "category"])
def test_from_request_rejects_boxed_float_time_index(dtype):
    with pytest.raises(ValueError, match="floating-point"):
        from_request(_request(past=_pandas_past([1, 2.5, 3], dtype)))


@pytest.mark.parametrize("dtype", ["object", "category"])
def test_from_request_reads_boxed_string_time_index(dtype):
    y, *_ = from_request(_request(past=_pandas_past(_STAMPS, dtype)))

    assert y.index.equals(pd.DatetimeIndex(_STAMPS, name="timestamp"))


def _pyarrow_past(values, arrow_type):
    table = pa.table(
        {"timestamp": pa.array(values, type=arrow_type), "sales": [1, 2, 3]}
    )
    return nw.from_native(table, eager_only=True)


def test_from_request_rejects_float_future_time_index():
    with pytest.raises(ValueError, match="floating-point"):
        from_request(
            _request(
                fh=1,
                past=_df(timestamp=[1, 2, 3], sales=[10, 20, 30], promo=[0, 1, 0]),
                future=_df(timestamp=[4.0], promo=[1]),
            )
        )


@pytest.mark.parametrize(
    "arrow_type",
    [pa.uint8(), pa.uint16(), pa.uint32(), pa.uint64()],
)
def test_from_request_normalizes_unsigned_pyarrow_time_index(arrow_type):
    y, *_ = from_request(_request(past=_pyarrow_past([1, 2, 3], arrow_type)))

    assert y.index.equals(pd.Index([1, 2, 3], dtype="int64", name="timestamp"))
    assert y.index.dtype == "int64"


@pytest.mark.parametrize(
    "dtype",
    [
        "uint8",
        "uint16",
        "uint32",
        "uint64",
        "UInt8",
        "UInt16",
        "UInt32",
        "UInt64",
    ],
)
def test_from_request_normalizes_unsigned_pandas_time_index(dtype):
    y, *_ = from_request(_request(past=_pandas_past([1, 2, 3], dtype)))

    assert y.index.equals(pd.Index([1, 2, 3], dtype="int64", name="timestamp"))
    assert y.index.dtype == "int64"


@pytest.mark.parametrize("dtype", ["object", "category"])
def test_from_request_reads_boxed_unsigned_integer_time_index(dtype):
    boxed = list(pd.Series([1, 2, 3], dtype="uint32").to_numpy())
    y, *_ = from_request(_request(past=_pandas_past(boxed, dtype)))

    assert y.index.equals(pd.Index([1, 2, 3], dtype="int64", name="timestamp"))
    assert y.index.dtype == "int64"


@pytest.mark.parametrize(
    "past",
    [
        pytest.param(
            _pandas_past([1, 2, pd.NA], "UInt32"),
            id="pandas_UInt32_na",
        ),
        pytest.param(
            _pandas_past([1, 2, pd.NA], "UInt64"),
            id="pandas_UInt64_na",
        ),
        pytest.param(
            _pyarrow_past([1, 2, None], pa.uint32()),
            id="pyarrow_uint32_null",
        ),
    ],
)
def test_from_request_rejects_missing_nullable_unsigned_time_index(past):
    with pytest.raises(ValueError, match="missing timestamp"):
        from_request(_request(past=past))


@pytest.mark.parametrize(
    "past",
    [
        pytest.param(
            _df(timestamp=[1, 2, 3], sales=[10, 20, 30], promo=[0, 1, 0]),
            id="past_int64",
        ),
        pytest.param(
            nw.from_native(
                pa.table(
                    {
                        "timestamp": pa.array([1, 2, 3], type=pa.uint32()),
                        "sales": [10, 20, 30],
                        "promo": [0, 1, 0],
                    }
                ),
                eager_only=True,
            ),
            id="past_uint32",
        ),
    ],
)
def test_from_request_normalizes_unsigned_future_time_index(past):
    future = nw.from_native(
        pa.table({"timestamp": pa.array([4], type=pa.uint32()), "promo": [1]}),
        eager_only=True,
    )

    _, X, X_future, _, _ = from_request(
        _request(fh=1, past=past, future=future, target=["sales"])
    )

    assert X is not None
    assert X_future is not None
    assert X.index.equals(pd.Index([1, 2, 3], dtype="int64", name="timestamp"))
    assert X.index.dtype == "int64"
    assert X_future.index.equals(pd.Index([4], dtype="int64", name="timestamp"))
    assert X_future.index.dtype == "int64"


@pytest.mark.parametrize(
    ("past", "fh", "expected_horizon"),
    [
        pytest.param(
            _pyarrow_past([2**63 - 4, 2**63 - 3, 2**63 - 2], pa.uint64()),
            1,
            [2**63 - 1],
            id="pyarrow_uint64_fh1_reaches_int64_max",
        ),
        pytest.param(
            _pandas_past([2**63 - 4, 2**63 - 3, 2**63 - 2], "UInt64"),
            1,
            [2**63 - 1],
            id="pandas_UInt64_fh1_reaches_int64_max",
        ),
    ],
)
def test_from_request_accepts_uint64_whose_horizon_fits_int64(
    past, fh, expected_horizon
):
    future = nw.from_native(
        pa.table({"timestamp": pa.array(expected_horizon, type=pa.uint64())}),
        eager_only=True,
    )
    y, _, X_future, horizon, _ = from_request(
        _request(fh=fh, past=past, future=future, static=_df(store=["urban"]))
    )

    assert y.index.equals(
        pd.Index([2**63 - 4, 2**63 - 3, 2**63 - 2], dtype="int64", name="timestamp")
    )
    assert y.index.dtype == "int64"
    assert X_future is not None
    assert X_future.index.equals(
        pd.Index(expected_horizon, dtype="int64", name="timestamp")
    )
    assert horizon.to_absolute(y.index[-1:]).to_pandas().tolist() == expected_horizon


@pytest.mark.parametrize(
    ("past", "fh"),
    [
        pytest.param(
            _pyarrow_past([2**63 - 3, 2**63 - 2, 2**63 - 1], pa.uint64()),
            1,
            id="pyarrow_uint64_max_fh1",
        ),
        pytest.param(
            _pyarrow_past([2**63 - 3, 2**63 - 2, 2**63 - 1], pa.uint64()),
            2,
            id="pyarrow_uint64_max_fh2",
        ),
        pytest.param(
            _pyarrow_past([2**63 - 4, 2**63 - 3, 2**63 - 2], pa.uint64()),
            2,
            id="pyarrow_uint64_max_minus_1_fh2",
        ),
        pytest.param(
            _pandas_past([2**63 - 3, 2**63 - 2, 2**63 - 1], "UInt64"),
            1,
            id="pandas_UInt64_max_fh1",
        ),
        pytest.param(
            _pandas_past([2**63 - 3, 2**63 - 2, 2**63 - 1], "int64"),
            1,
            id="pandas_int64_max_fh1",
        ),
    ],
)
def test_from_request_rejects_integer_horizon_overflow(past, fh):
    with pytest.raises(ValueError, match="signed 64-bit integer"):
        from_request(_request(fh=fh, past=past))


@pytest.mark.parametrize(
    "past",
    [
        pytest.param(
            _pyarrow_past([2**63, 2**63 + 1, 2**63 + 2], pa.uint64()),
            id="pyarrow_uint64",
        ),
        pytest.param(
            _pyarrow_past([1, 2, 2**63], pa.uint64()),
            id="pyarrow_uint64_mixed_range",
        ),
        pytest.param(
            _pandas_past([2**63 - 2, 2**63 - 1, 2**63], "uint64"),
            id="pandas_uint64_boundary",
        ),
        pytest.param(
            _pandas_past([2**63, 2**63 + 1, 2**63 + 2], "UInt64"),
            id="pandas_UInt64",
        ),
        pytest.param(
            _pandas_past([2**64 - 3, 2**64 - 2, 2**64 - 1], "uint64"),
            id="pandas_uint64_max",
        ),
        pytest.param(
            _pandas_past(
                list(
                    pd.Series([2**63, 2**63 + 1, 2**63 + 2], dtype="uint64").to_numpy()
                ),
                "object",
            ),
            id="boxed_object_uint64",
        ),
    ],
)
def test_from_request_rejects_uint64_above_int64_max(past):
    with pytest.raises(ValueError, match="signed 64-bit integer"):
        from_request(_request(past=past))


def test_from_request_rejects_uint64_future_above_int64_max():
    past = nw.from_native(
        pa.table(
            {
                "timestamp": pa.array(
                    [2**63 - 4, 2**63 - 3, 2**63 - 2], type=pa.uint64()
                ),
                "sales": [10, 20, 30],
                "promo": [0, 1, 0],
            }
        ),
        eager_only=True,
    )
    future = nw.from_native(
        pa.table({"timestamp": pa.array([2**63], type=pa.uint64()), "promo": [1]}),
        eager_only=True,
    )

    with pytest.raises(ValueError, match="signed 64-bit integer"):
        from_request(_request(fh=1, past=past, future=future, target=["sales"]))


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        pytest.param(
            {"past": _df(timestamp=[], sales=[])},
            "no rows to forecast from",
            id="empty_past",
        ),
        pytest.param(
            {"past": _df(timestamp=_STAMPS, sales=["1", "2", "3"])},
            "not numeric",
            id="string_numbers",
        ),
        pytest.param(
            {
                "past": _df(
                    timestamp=_STAMPS, sales=[1, 2, 3], region=["EU", "US", "EU"]
                ),
                "target": ["sales", "region"],
            },
            "not numeric",
            id="string_column_as_target",
        ),
        pytest.param(
            {"past": _df(timestamp=_STAMPS, sales=[True, False, True])},
            "not numeric",
            id="boolean_target",
        ),
        pytest.param(
            {
                "past": _df(timestamp=_STAMPS, sales=[1, 2, 3]),
                "time": "sales",
                "target": ["timestamp"],
            },
            "not numeric",
            id="time_points_at_value_column",
        ),
    ],
)
def test_from_request_rejects_unusable_target(kwargs, match):
    with pytest.raises(ValueError, match=match):
        from_request(_request(**kwargs))


def test_from_request_allows_irregular_integer_index():
    """Integer indexes are positional, so they need no inferred frequency."""
    y, *_ = from_request(_request(past=_df(timestamp=[0, 5, 19], sales=[1, 2, 3])))

    assert y.index.equals(pd.Index([0, 5, 19], name="timestamp"))


def test_from_request_passes_shared_columns_as_exogenous():
    """A non-target column in both past and future becomes a covariate."""
    _, X, X_future, _, _ = from_request(
        _request(
            fh=1,
            past=_df(timestamp=_STAMPS, sales=[120, 135, 128], promo=[0, 1, 0]),
            future=_df(timestamp=["2024-01-04"], promo=[1]),
            target=["sales"],
        )
    )

    assert X is not None
    assert X_future is not None
    assert list(X.columns) == ["promo"]
    assert list(X_future.columns) == ["promo"]
    assert X_future["promo"].tolist() == [1]


def test_from_request_combines_covariates_and_static():
    _, X, X_future, _, _ = from_request(
        _request(
            fh=1,
            past=_df(timestamp=_STAMPS, sales=[120, 135, 128], promo=[0, 1, 0]),
            future=_df(timestamp=["2024-01-04"], promo=[1]),
            target=["sales"],
            static=_df(store=["urban"]),
        )
    )

    assert X is not None
    assert X_future is not None
    assert list(X.columns) == ["promo", "store"]
    assert list(X_future.columns) == ["promo", "store"]


def test_from_request_trims_future_to_the_horizon():
    """Future rows beyond ``fh`` are dropped so X_future matches the horizon."""
    _, _, X_future, _, _ = from_request(
        _request(
            fh=1,
            past=_df(timestamp=_STAMPS, sales=[120, 135, 128], promo=[0, 1, 0]),
            future=_df(timestamp=["2024-01-04", "2024-01-05"], promo=[1, 0]),
            target=["sales"],
        )
    )

    assert X_future is not None
    assert X_future.index.equals(pd.DatetimeIndex(["2024-01-04"], name="timestamp"))


def test_from_request_rejects_future_that_misses_the_horizon():
    with pytest.raises(ValueError, match="timestamp\\(s\\) being forecast"):
        from_request(
            _request(
                fh=1,
                past=_df(timestamp=_STAMPS, sales=[120, 135, 128], promo=[0, 1, 0]),
                future=_df(timestamp=["2024-02-01"], promo=[1]),
                target=["sales"],
            )
        )


def test_from_request_ignores_columns_missing_from_either_frame():
    """Exogenous use needs history and future values, so one-sided columns drop."""
    _, X, X_future, _, _ = from_request(
        _request(
            fh=1,
            past=_df(timestamp=_STAMPS, sales=[120, 135, 128], past_only=[1, 2, 3]),
            future=_df(timestamp=["2024-01-04"], future_only=[9]),
            target=["sales"],
        )
    )

    assert X is None
    assert X_future is None


def test_from_request_validates_the_future_index():
    """The future index is checked even when it carries no covariate."""
    with pytest.raises(ValueError, match="not sorted in increasing order"):
        from_request(
            _request(
                fh=2,
                future=_df(timestamp=["2024-01-05", "2024-01-04"]),
                static=_df(store=["urban"]),
            )
        )


def test_to_response():
    preds = pd.DataFrame(
        {"sales": [120.0]},
        index=pd.DatetimeIndex(["2024-01-02"], name="timestamp"),
    )

    response = to_response(preds, _request())

    assert isinstance(response, CoercedPredictResponse)
    assert isinstance(response.predictions, nw.DataFrame)
    assert response.model == "naive"
    assert response.quantiles is None
