import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

from tserve.client import Client
from tserve.client.transports.http import HttpTransport
from tserve.runtime.registry import SKTIME_REGISTRY
from tserve.server import Server
from tserve.types import HealthResult, ModelInfo, StatsResult


def create_client(model=None):
    server = Server(model=model)
    app = server.app
    httpx_client = TestClient(app)
    client = Client(
        server.url,
        transport=HttpTransport(server.url, httpx_client=httpx_client),
    )
    return client


client = create_client()

PAST = {
    "timestamp": [
        "2024-01-01",
        "2024-01-02",
        "2024-01-03",
        "2024-01-04",
        "2024-01-05",
    ],
    "sales": [120, 135, 128, 142, 138],
    "price": [9.99, 9.49, 9.99, 8.99, 9.99],
    "promo": [0, 1, 0, 1, 0],
}


def test_health():
    assert client.health() == HealthResult(status="ok")


def test_models():
    assert client.models().models == [
        ModelInfo(id="naive", executor="sktime", source="registry")
    ]


def test_stats():
    stats = client.stats()

    assert isinstance(stats, StatsResult)
    assert stats.uptime_s >= 0
    assert "naive" in stats.models
    assert stats.models["naive"].executor == "sktime"


def test_close():
    extra = create_client()
    extra.close()

    with pytest.raises(RuntimeError, match="closed"):
        extra.health()


def test_context_manager():
    with create_client() as extra:
        assert extra.health() == HealthResult(status="ok")

    with pytest.raises(RuntimeError, match="closed"):
        extra.health()


def test_predict():
    result = client.predict(
        past=PAST,
        future={
            "timestamp": ["2024-01-06", "2024-01-07", "2024-01-08"],
            "price": [8.99, 9.99, 8.99],
        },
        static={"store_type": ["urban"]},
        time="timestamp",
        target=["sales"],
        fh=3,
        model="naive",
        quantiles=[0.1, 0.5, 0.9],
    )

    assert result.model == "naive"
    assert result.request_id
    assert list(result.predictions["sales"]) == [142.5, 147.0, 151.5]
    assert result.quantiles is not None
    assert len(result.quantiles["timestamp"]) == 3


def test_predict_unknown_model():
    with pytest.raises(RuntimeError, match="chronos_2"):
        client.predict(
            past=PAST,
            time="timestamp",
            target=["sales"],
            fh=3,
            model="chronos_2",
        )


def test_predict_parity_sktime():
    from sktime.datasets import load_airline
    from sktime.registry import craft
    from sktime.split import temporal_train_test_split

    model = "naive"
    fh = 3
    y = load_airline()
    y_train, _ = temporal_train_test_split(y, test_size=fh)

    sktime_pred = (
        craft(SKTIME_REGISTRY[model]["spec"], safe=True)
        .fit(y_train, fh=list(range(1, fh + 1)))
        .predict()
    )

    past = y_train.to_frame().reset_index()
    time = past.columns[0]
    past[time] = past[time].dt.to_timestamp()

    result = client.predict(
        past=past,
        time=time,
        target=[y_train.name],
        fh=fh,
        model=model,
    )

    assert result.model == model
    assert result.request_id
    np.testing.assert_allclose(
        result.predictions[y_train.name].to_numpy(),
        sktime_pred.to_numpy().reshape(-1),
        rtol=1e-5,
        atol=1e-4,
    )


def test_predict_parity_sktime_exog():
    pytest.importorskip("transformers")
    pytest.importorskip("torch")

    from sktime.datasets import load_longley
    from sktime.registry import craft
    from sktime.split import temporal_train_test_split

    model = "ttm_r3"
    fh = 2
    y, X = load_longley()
    y_train, _, X_train, X_future = temporal_train_test_split(y, X, test_size=fh)

    sktime_pred = (
        craft(SKTIME_REGISTRY[model]["spec"], safe=True)
        .fit(y_train, X=X_train, fh=list(range(1, fh + 1)))
        .predict(X=X_future)
    )

    past = pd.concat([y_train.to_frame(), X_train], axis=1).reset_index()
    future = X_future.reset_index()
    past["Period"] = past["Period"].dt.to_timestamp()
    future["Period"] = future["Period"].dt.to_timestamp()

    ttm_client = create_client(model=[model])
    result = ttm_client.predict(
        past=past,
        future=future,
        time="Period",
        target=["TOTEMP"],
        fh=fh,
        model=model,
    )

    assert result.model == model
    assert result.request_id
    np.testing.assert_allclose(
        result.predictions["TOTEMP"].to_numpy(),
        sktime_pred.to_numpy().reshape(-1),
        rtol=1e-5,
        atol=1e-4,
    )


def test_predict_unsigned_integer_pyarrow_bytes_path():
    past = pa.table(
        {
            "timestamp": pa.array([1, 2, 3], type=pa.uint32()),
            "sales": [120, 135, 128],
            "promo": [0, 1, 0],
        }
    )
    future = pa.table(
        {
            "timestamp": pa.array([4], type=pa.uint32()),
            "promo": [1],
        }
    )

    result = client.predict(
        past=past,
        future=future,
        time="timestamp",
        target=["sales"],
        fh=1,
        model="naive",
    )

    assert isinstance(result.predictions, pa.Table)
    assert result.predictions.schema.field("timestamp").type == pa.int64()
    assert result.predictions.to_pydict() == {
        "timestamp": [4],
        "sales": [132.0],
    }
