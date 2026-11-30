import io
import pytest
import pandas as pd
from datetime import date
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.db.base import Base
from app.db.session import get_db
from app.models import ExcelUploadLog, LivestockInventory, DebtControl, FinancialInvestment, RealEstate, VehicleFleet
from generate_sample_excel import generate_sample_excel


@pytest.fixture()
def isolated_client():
    """Provides a TestClient backed by an isolated in-memory SQLite database."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c, TestingSessionLocal
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)


def test_root_redirects_to_docs(isolated_client):
    client, _ = isolated_client
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code in (302, 307)
    assert resp.headers["location"] == "/docs"


def test_empty_db_endpoints(isolated_client):
    client, _ = isolated_client

    assert client.get("/api/debts").json() == []
    assert client.get("/api/investments").json() == []
    assert client.get("/api/real-estate").json() == []
    assert client.get("/api/vehicles").json() == []
    assert client.get("/api/livestock").json() == []

    live_sum = client.get("/api/livestock/summary")
    assert live_sum.status_code == 200
    assert live_sum.json()["upload_id"] is None
    assert live_sum.json()["total_cabecas"] == 0

    dash_sum = client.get("/api/dashboard/summary")
    assert dash_sum.status_code == 200
    assert dash_sum.json()["upload_id"] is None
    assert float(dash_sum.json()["net_worth"]) == 0.0

    dash_hist = client.get("/api/dashboard/history")
    assert dash_hist.status_code == 200
    assert dash_hist.json() == []


def test_upload_validation_errors_and_delete_404(isolated_client):
    client, _ = isolated_client

    # Invalid file extension
    resp = client.post(
        "/api/upload",
        files={"file": ("notes.txt", b"hello world", "text/plain")},
    )
    assert resp.status_code == 400
    assert "extensão" in resp.json()["detail"].lower()

    # Valid extension but invalid bytes
    resp = client.post(
        "/api/upload",
        files={"file": ("fake.xlsx", b"%PDF-1.4 not an excel", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert resp.status_code == 400

    # Valid xlsx structure with unrecognized sheets
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        pd.DataFrame({"Col": [1]}).to_excel(writer, sheet_name="Unknown", index=False)
    buf.seek(0)
    resp = client.post(
        "/api/upload",
        files={"file": ("unknown.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert resp.status_code == 400

    # Delete non-existent upload
    del_resp = client.delete("/api/upload/999999")
    assert del_resp.status_code == 404


def test_upload_excel_alias_and_default_upload_id_queries(isolated_client, tmp_path):
    client, _ = isolated_client
    excel_path = tmp_path / "sample.xlsx"
    generate_sample_excel(str(excel_path))

    with open(excel_path, "rb") as f:
        resp = client.post(
            "/api/upload-excel",
            files={"file": ("sample.xlsx", f, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
    assert resp.status_code == 201
    upload_id = resp.json()["upload_id"]

    # Query without upload_id (defaults to latest) + desc sort + reference_date filter
    debts_desc = client.get("/api/debts?sort_order=desc")
    assert debts_desc.status_code == 200
    assert len(debts_desc.json()) == 2

    invs = client.get("/api/investments")
    assert invs.status_code == 200
    assert len(invs.json()) == 9
    ref_date = invs.json()[0]["reference_date"]
    invs_filtered = client.get(f"/api/investments?upload_id={upload_id}&reference_date={ref_date}")
    assert invs_filtered.status_code == 200
    assert len(invs_filtered.json()) >= 1

    assert len(client.get("/api/real-estate").json()) == 3
    assert len(client.get("/api/vehicles").json()) == 2
    assert len(client.get("/api/livestock").json()) == 2

    # Detailed livestock summary (non-consolidated fallback)
    live_sum = client.get("/api/livestock/summary")
    assert live_sum.status_code == 200
    data = live_sum.json()
    assert data["has_consolidated_summary"] is False
    assert data["total_cabecas"] > 0
    assert len(data["distribuicao_local"]) >= 1
    assert len(data["distribuicao_uf"]) >= 1
    assert len(data["distribuicao_operador"]) >= 1

    # Dashboard history
    hist = client.get(f"/api/dashboard/history?upload_id={upload_id}")
    assert hist.status_code == 200
    assert len(hist.json()) >= 1


def test_livestock_summary_consolidated_and_empty_items(isolated_client):
    client, SessionLocal = isolated_client
    db = SessionLocal()
    try:
        # Upload with no livestock items and no consolidated summary
        empty_log = ExcelUploadLog(filename="empty_live.xlsx", records_ingested={})
        db.add(empty_log)
        db.flush()
        empty_id = empty_log.id

        # Upload with consolidated livestock summary_metrics
        cons_log = ExcelUploadLog(
            filename="cons_live.xlsx",
            records_ingested={"livestock_inventory": 2},
            summary_metrics={
                "livestock": {
                    "has_consolidated_summary": True,
                    "header_message": "Resumo Semanal",
                    "total_cabecas": 1000,
                    "valor_rebanho": 5000000.0,
                    "valor_medio_cabeca": 5000.0,
                    "peso_medio_cabeca": 360.5,
                    "frete_total": 100000.0,
                    "comissao_total": 50000.0,
                    "investimento_total": 5150000.0,
                    "distribuicao_local": [
                        {"local": "Confinamento", "cabecas": 600, "pct_cabecas": 0.6, "valor": 3000000.0, "pct_valor": 0.6}
                    ],
                    "distribuicao_uf": [
                        {"uf": "MT", "cabecas": 600, "valor": 3000000.0, "valor_medio": 5000.0, "pct_valor": 0.6}
                    ],
                    "distribuicao_operador": [
                        {"operador": "Tripoloni", "cabecas": 600, "valor": 3000000.0, "valor_medio": 5000.0, "pct_valor": 0.6, "filtro": "Tripoloni"}
                    ],
                }
            },
        )
        db.add(cons_log)
        db.commit()
        cons_id = cons_log.id
    finally:
        db.close()

    resp_empty = client.get(f"/api/livestock/summary?upload_id={empty_id}")
    assert resp_empty.status_code == 200
    assert resp_empty.json()["total_cabecas"] == 0
    assert resp_empty.json()["has_consolidated_summary"] is False

    resp_cons = client.get(f"/api/livestock/summary?upload_id={cons_id}")
    assert resp_cons.status_code == 200
    body = resp_cons.json()
    assert body["has_consolidated_summary"] is True
    assert body["total_cabecas"] == 1000
    assert float(body["investimento_total"]) == 5150000.0
    assert body["distribuicao_local"][0]["local"] == "Confinamento"
    assert body["distribuicao_uf"][0]["uf"] == "MT"
    assert body["distribuicao_operador"][0]["operador"] == "Tripoloni"
