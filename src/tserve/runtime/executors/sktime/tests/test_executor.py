import time
from concurrent.futures import ThreadPoolExecutor

import narwhals as nw
import pandas as pd
import pyarrow as pa
import pytest
from sktime.forecasting.naive import NaiveForecaster

from tserve.runtime.executors.sktime.executor import SktimeExecutor
from tserve.types.models import CoercedPredictRequest, CoercedPredictResponse, ModelInfo


def _df(**columns):
    return nw.from_dict(columns, backend="pyarrow")


def _request(**kwargs):
    payload = {
        "past": _df(
            timestamp=["2024-01-01", "2024-01-02", "2024-01-03"],
            sales=[120, 135, 128],
        ),
        "time": "timestamp",
        "target": ["sales"],
        "fh": 1,
        "model": "naive",
    }
    payload.update(kwargs)
    return CoercedPredictRequest.model_validate(payload)


def test_load():
    executor = SktimeExecutor()

    executor.load(ModelInfo(id="naive", executor="sktime", source="registry"), "naive")

    assert executor._forecaster is not None
    assert not executor._forecaster.is_fitted


def test_warmup():
    executor = SktimeExecutor()
    executor.load(ModelInfo(id="naive", executor="sktime", source="registry"), "naive")

    executor.warmup()

    assert executor._forecaster.is_fitted


def test_load_object():
    executor = SktimeExecutor()
    model = NaiveForecaster()

    executor.load(ModelInfo(id="mine", executor="sktime", source="object"), model)

    assert executor._forecaster is model


def test_load_craft():
    executor = SktimeExecutor()

    executor.load(
        ModelInfo(id="mine", executor="sktime", source="craft"),
        "NaiveForecaster()",
    )

    assert isinstance(executor._forecaster, NaiveForecaster)
    assert not executor._forecaster.is_fitted


def test_load_craft_rejects_class():
    executor = SktimeExecutor()

    with pytest.raises(TypeError, match="forecaster instance"):
        executor.load(
            ModelInfo(id="mine", executor="sktime", source="craft"),
            "NaiveForecaster",
        )


def test_load_path(tmp_path):
    zip_path = tmp_path / "naive.zip"
    NaiveForecaster().save(tmp_path / "naive")

    executor = SktimeExecutor()
    executor.load(
        ModelInfo(id="naive", executor="sktime", source="directory"), zip_path
    )

    assert isinstance(executor._forecaster, NaiveForecaster)


def test_predict():
    executor = SktimeExecutor()
    executor.load(ModelInfo(id="naive", executor="sktime", source="registry"), "naive")

    response = executor.predict(_request())

    assert isinstance(response, CoercedPredictResponse)
    assert isinstance(response.predictions, nw.DataFrame)
    assert response.model == "naive"


class _SlowNaive(NaiveForecaster):
    """``NaiveForecaster`` whose fit takes as long as a foundation model's."""

    def _fit(self, y, X=None, fh=None):
        fitted = super()._fit(y, X=X, fh=fh)
        time.sleep(0.01)
        return fitted


def test_predict_concurrent_requests_get_their_own_forecast():
    executor = SktimeExecutor()
    executor.load(
        ModelInfo(id="slow", executor="sktime", source="object"), _SlowNaive()
    )

    def forecast(level):
        n_rows = 10 + level
        request = _request(
            past=_df(t=list(range(n_rows)), y=[float(level)] * n_rows),
            time="t",
            target=["y"],
            model="slow",
        )
        return executor.predict(request).predictions.to_dict(as_series=False)

    levels = range(32)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(forecast, levels))

    for level, result in zip(levels, results, strict=True):
        assert result == {"t": [10 + level], "y": [float(level)]}


@pytest.mark.parametrize(
    "past",
    [
        pytest.param(
            nw.from_native(
                pa.table(
                    {
                        "timestamp": pa.array([1, 2, 3], type=arrow_type),
                        "sales": [120, 135, 128],
                    }
                ),
                eager_only=True,
            ),
            id=f"pyarrow_{arrow_type}",
        )
        for arrow_type in [pa.uint8(), pa.uint16(), pa.uint32(), pa.uint64()]
    ]
    + [
        pytest.param(
            nw.from_native(
                pd.DataFrame(
                    {
                        "timestamp": pd.Series([1, 2, 3], dtype="UInt8"),
                        "sales": [120, 135, 128],
                    }
                ),
                eager_only=True,
            ),
            id="pandas_UInt8",
        )
    ],
)
def test_predict_supports_unsigned_integer_time_index(past):
    executor = SktimeExecutor()
    executor.load(ModelInfo(id="naive", executor="sktime", source="registry"), "naive")

    response = executor.predict(_request(past=past))

    assert response.predictions["timestamp"].dtype == nw.Int64
    assert response.predictions.to_dict(as_series=False) == {
        "timestamp": [4],
        "sales": [132.0],
    }


def test_predict_supports_uint8_crossing_255_and_uint32_future():
    executor = SktimeExecutor()
    executor.load(ModelInfo(id="naive", executor="sktime", source="registry"), "naive")

    past_uint8 = nw.from_native(
        pa.table(
            {
                "timestamp": pa.array([253, 254, 255], type=pa.uint8()),
                "sales": [10, 20, 30],
            }
        ),
        eager_only=True,
    )
    res_uint8 = executor.predict(_request(past=past_uint8))
    assert res_uint8.predictions.to_dict(as_series=False) == {
        "timestamp": [256],
        "sales": [40.0],
    }

    past_uint32 = nw.from_native(
        pa.table(
            {
                "timestamp": pa.array([1, 2, 3], type=pa.uint32()),
                "sales": [10, 20, 30],
                "promo": [0, 1, 0],
            }
        ),
        eager_only=True,
    )
    future_uint32 = nw.from_native(
        pa.table({"timestamp": pa.array([4], type=pa.uint32()), "promo": [1]}),
        eager_only=True,
    )
    res_future = executor.predict(_request(past=past_uint32, future=future_uint32))
    assert res_future.predictions["timestamp"].dtype == nw.Int64
    assert res_future.predictions.to_dict(as_series=False) == {
        "timestamp": [4],
        "sales": [40.0],
    }

    res_quantiles = executor.predict(
        CoercedPredictRequest(
            model="naive",
            past=past_uint32,
            future=future_uint32,
            time="timestamp",
            target=["sales"],
            fh=1,
            quantiles=[0.1, 0.9],
        )
    )
    assert res_quantiles.quantiles is not None
    assert res_quantiles.quantiles["timestamp"].dtype == nw.Int64
    assert res_quantiles.quantiles["timestamp"].to_list() == [4]


def test_predict_supports_uint64_up_to_int64_max_and_rejects_horizon_overflow():
    executor = SktimeExecutor()
    executor.load(ModelInfo(id="naive", executor="sktime", source="registry"), "naive")

    past_ok = nw.from_native(
        pa.table(
            {
                "timestamp": pa.array(
                    [2**63 - 4, 2**63 - 3, 2**63 - 2], type=pa.uint64()
                ),
                "sales": [10.0, 20.0, 30.0],
            }
        ),
        eager_only=True,
    )
    res_ok = executor.predict(_request(past=past_ok, fh=1))
    assert res_ok.predictions.to_dict(as_series=False) == {
        "timestamp": [2**63 - 1],
        "sales": [40.0],
    }

    with pytest.raises(ValueError, match="signed 64-bit integer"):
        executor.predict(_request(past=past_ok, fh=2))

    past_at_max = nw.from_native(
        pa.table(
            {
                "timestamp": pa.array(
                    [2**63 - 3, 2**63 - 2, 2**63 - 1], type=pa.uint64()
                ),
                "sales": [10.0, 20.0, 30.0],
            }
        ),
        eager_only=True,
    )
    with pytest.raises(ValueError, match="signed 64-bit integer"):
        executor.predict(_request(past=past_at_max, fh=1))
