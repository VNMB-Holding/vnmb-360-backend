import io
import math
from datetime import date, datetime
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.models import ExcelUploadLog, FinancialInvestment, RealEstate
from app.services.dashboard import DashboardService
from app.services.excel_parser import (
    ExcelParserService,
    clean_numeric,
    parse_date,
    validate_excel_bytes,
    find_header_row,
)


def test_clean_numeric_edge_cases():
    assert clean_numeric(float("nan")) is None
    assert clean_numeric(float("inf")) is None
    assert clean_numeric(-500.25, abs_val=True) == 500.25
    assert clean_numeric("1234,56") == 1234.56
    assert clean_numeric("nao_numero") is None
    assert clean_numeric("") is None


def test_parse_date_edge_cases():
    assert parse_date(datetime(2026, 5, 10, 14, 30)) == date(2026, 5, 10)
    assert parse_date(date(2026, 5, 10)) == date(2026, 5, 10)
    assert parse_date(pd.Timestamp("2026-05-10")) == date(2026, 5, 10)
    assert parse_date("2026-05-10 14:30:00") == date(2026, 5, 10)
    assert parse_date("May 10, 2026") == date(2026, 5, 10)
    assert parse_date("not-a-date") is None


def test_validate_excel_bytes_and_find_header():
    with pytest.raises(ValueError, match="vazio"):
        validate_excel_bytes(b"")
    with pytest.raises(ValueError, match="vazio"):
        validate_excel_bytes(b"123")
    with pytest.raises(ValueError, match="inválido"):
        validate_excel_bytes(b"NOTEXCEL12345")

    # Corrupted zip header passed as BytesIO
    bad_zip = io.BytesIO(b"PK\x03\x04corrupted_payload")
    with pytest.raises(ValueError, match="Não foi possível abrir"):
        ExcelParserService.parse_excel(bad_zip)

    df = pd.DataFrame([["foo", "bar"], ["baz", "qux"]])
    assert find_header_row(df, ["NONEXISTENT", "MISSING"]) == 0


def _build_synthetic_v4_workbook() -> bytes:
    """Builds a synthetic multi-sheet Excel workbook covering v2/v4 parser paths."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        # 1. Planilhão (with RECEBIVEIS + debt rows)
        df_plan = pd.DataFrame([
            ["RECEBIVEIS", 2000000000.0, None, None, None],
            ["DATA", "SALDO INICIAL", "APLICACOES", "RESGATES", "SALDO FINAL"],
            [date(2026, 1, 10), 1000000.0, 50000.0, 0.0, 1050000.0],
        ])
        df_plan.to_excel(writer, sheet_name="1| Planilhão", index=False, header=False)

        # 2. BI Celular (category yields)
        df_cel = pd.DataFrame([
            ["CATEGORIA", "VALOR", "RENDIM 2026", "RENDIM % CDI 2026"],
            ["▸ Planilhão", 1050000.0, 0.139, 1.05],
            ["▸ Investimentos", 500000.0, 0.12, 0.95],
            ["▸ Imóveis", 2000000.0, 0.08, 0.60],
            ["▸ Gado", 3000000.0, 0.139, 1.05],
            ["▸ Caixa", 250000.0, 0.11, 0.90],
            ["▸ Bens Móveis", 400000.0, 0.05, 0.40],
            ["TOTAL", 7200000.0, None, None],
        ])
        df_cel.to_excel(writer, sheet_name="BI Celular", index=False, header=False)

        # 3. Resumo (weekly variations + evolution table)
        df_res = pd.DataFrame([
            ["VARIACAO SEMANAL", 150000.0, None],
            ["VARIACAO ACUMULADA", 450000.0, None],
            ["CDI SEMANAL", 0.25, None],
            ["CDI ACUMULADO", 2.15, None],
            ["EVOLUCAO DO PATRIMONIO TOTAL", None, None],
            ["SEMANA", "DATA", "PATRIMONIO TOTAL"],
            [1, date(2026, 1, 5), 10000000.0],
            [2, date(2026, 1, 12), 10150000.0],
            ["ALOCACAO", None, None],
        ])
        df_res.to_excel(writer, sheet_name="Resumo", index=False, header=False)

        # 4. Rebanho (consolidated format)
        df_reb = pd.DataFrame([
            ["Relatório Semanal Rebanho", None, None, None, None, None],
            ["TOTAL DE CABECAS", 1000, "VALOR DO REBANHO", 5000000.0, "VALOR MEDIO / CABECA", 5000.0],
            ["PESO MEDIO / CABECA", 365.0, "FRETE TOTAL", 100000.0, "COMISSAO TOTAL", 50000.0],
            ["INVESTIMENTO TOTAL", 5150000.0, None, None, None, None],
            ["DISTRIBUICAO POR LOCAL", None, None, None, None, None],
            ["LOCAL", "CABECAS", "% CAB", "VALOR", "% VAL", None],
            ["Confinamento", 600, 0.6, 3000000.0, 0.6, None],
            ["Recria", 400, 0.4, 2000000.0, 0.4, None],
            ["TOTAL", 1000, 1.0, 5000000.0, 1.0, None],
            ["DISTRIBUICAO POR UF", None, None, None, None, None],
            ["UF", "CABECAS", "VALOR", "MEDIO", "% VAL", None],
            ["MT", 500, 2500000.0, 5000.0, 0.5, None],
            ["SP", 300, 1500000.0, 5000.0, 0.3, None],
            ["MS", 200, 1000000.0, 5000.0, 0.2, None],
            ["TOTAL", 1000, 5000000.0, 5000.0, 1.0, None],
            ["DISTRIBUICAO POR OPERADOR", None, None, None, None, None],
            ["OPERADOR", "CABECAS", "VALOR", "MEDIO", "% VAL", "FILTRO"],
            ["Tripoloni", 400, 2000000.0, 5000.0, 0.4, "Tripoloni"],
            ["Pura Fé", 300, 1500000.0, 5000.0, 0.3, "Pura Fé"],
            ["JBS", 200, 1000000.0, 5000.0, 0.2, "JBS"],
            ["Juína", 100, 500000.0, 5000.0, 0.1, "Juína"],
            ["TOTAL", 1000, 5000000.0, 5000.0, 1.0, None],
        ])
        df_reb.to_excel(writer, sheet_name="Rebanho", index=False, header=False)

        # 5. Bens Móveis (vehicles + aeronaves)
        df_veh = pd.DataFrame([
            ["ITEM", "VEICULO", "ANO FAB", "ANO MOD", "PLACA", "VALOR MERCADO"],
            [1, "Toyota Hilux", 2023, 2024, "ABC1D23", 320000.0],
            ["TOTAL", None, None, None, None, 320000.0],
            ["AERONAVE", "VALOR USD", "VALOR R$", "DIVIDA R$", "LIQUIDO R$", None],
            ["GULFSTREAM G650", 30000000.0, 150000000.0, 10000000.0, 140000000.0, None],
            ["CESSNA SOVEREIGN", 4000000.0, 20000000.0, 3000000.0, None, None],
            ["RESUMO", None, None, None, None, None],
        ])
        df_veh.to_excel(writer, sheet_name="Bens Móveis", index=False, header=False)

    buf.seek(0)
    return buf.getvalue()


def test_parse_synthetic_v4_workbook():
    raw = _build_synthetic_v4_workbook()
    data = ExcelParserService.parse_excel(raw)

    sm = data["summary_metrics"]
    assert sm["recebiveis"] == 2000000000.0
    assert sm["weekly_variation_val"] == 150000.0
    assert sm["accumulated_variation_val"] == 450000.0
    assert sm["cdi_weekly_pp"] == 0.25
    assert sm["cdi_accumulated_pp"] == 2.15
    assert len(sm["weekly_evolution"]) == 2

    yields = sm["category_yields"]
    assert yields["planilhao"]["rendim_2026"] == 0.139
    assert yields["investimentos"]["rendim_cdi_2026"] == 0.95
    assert yields["imoveis"]["name"] == "Imóveis"
    assert yields["gado"]["rendim_2026"] == 0.139
    assert yields["caixa"]["rendim_2026"] == 0.11
    assert yields["bens_moveis"]["rendim_2026"] == 0.05

    live_meta = sm["livestock"]
    assert live_meta["has_consolidated_summary"] is True
    assert live_meta["total_cabecas"] == 1000
    assert len(data["livestock_inventory"]) == 4

    aeronaves = [v for v in data["vehicle_fleet"] if "AERONAVE" in v["vehicle_description"]]
    assert len(aeronaves) == 2
    gulf = next(a for a in aeronaves if "GULFSTREAM" in a["vehicle_description"])
    cessna = next(a for a in aeronaves if "CESSNA" in a["vehicle_description"])
    assert gulf["market_value"] == 140000000.0
    assert cessna["market_value"] == 17000000.0


def test_dashboard_service_fallback_branches():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        # Empty DB
        empty_sum = DashboardService.get_summary(db)
        assert empty_sum.upload_id is None
        assert DashboardService.get_history(db) == []

        # Upload with only real estate (no debts, no investments, no weekly_evolution)
        log = ExcelUploadLog(
            filename="minimal.xlsx",
            records_ingested={"real_estate": 1},
            summary_metrics={"recebiveis": 500000.0},
        )
        db.add(log)
        db.flush()
        db.add(RealEstate(upload_id=log.id, description="Fazenda Teste", market_value=1500000.0))
        db.add(FinancialInvestment(upload_id=log.id, reference_date=date(2026, 1, 10), asset_name="CAIXA", amount=100000.0))
        db.commit()

        summary = DashboardService.get_summary(db, upload_id=log.id)
        assert float(summary.total_real_estate) == 1500000.0
        assert float(summary.total_caixa) == 100000.0
        assert float(summary.recebiveis) == 500000.0
        assert len(summary.evolution_history) == 1
        assert summary.evolution_history[0].semana == "Semana Atual"
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)
