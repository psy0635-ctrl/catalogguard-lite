# 역할: Streamlit 앱이 업로드 전 초기 화면에서 예외 없이 렌더링되는지 테스트합니다.
import copy

import pytest

from clients import catalogguard_api
from conftest import build_authenticated_app_test, run_authenticated_app_test
from core import inspection_service, result_exporter
from streamlit.testing.v1 import AppTest
from ui import auth as ui_auth


GROUP_CATEGORY_TEST_CSV = """product_group_id,product_id,product_name,category,color,size,stock,price,image_path
G001,P001,기본 반팔 티셔츠 블랙,TOP,BLACK,M,10,19900,image1.jpg
G001,P002,기본 반팔 티셔츠 화이트,TOP,WHITE,M,10,19900,image2.jpg
G001,P003,기본 반팔 티셔츠 네이비,ACCESSORY,NAVY,M,10,19900,image3.jpg
G002,P004,데님 팬츠 블랙,BOTTOM,BLACK,28,10,39900,image4.jpg
G002,P005,데님 팬츠 블루,bottom,BLUE,30,10,39900,image5.jpg
G003,P006,가죽 가방,ACCESSORY,BLACK,FREE,5,79000,image6.jpg
""".encode("utf-8")
VALID_REQUEST_ID = "a29ae9a1c62f4152bb96f6513c323d96"
JOB_ID = "12345678-1234-5678-1234-567812345678"
SECOND_JOB_ID = "87654321-4321-8765-4321-876543218765"


GROUP_CATEGORY_RESULTS = [
    {
        "status": "오류",
        "product_group_id": "G001",
        "product_id": product_id,
        "error_field": "상품 그룹 카테고리 불일치",
        "reason": (
            "상품 그룹 'G001'에 서로 다른 카테고리 'TOP', 'ACCESSORY'가 "
            "함께 등록되어 있습니다."
        ),
        "recommendation": (
            "같은 상품 그룹의 상품이 동일한 카테고리를 사용하도록 "
            "product_group_id 또는 category 값을 확인하세요."
        ),
        "risk_level": "중간",
    }
    for product_id in ("P001", "P002", "P003")
]
GROUP_CATEGORY_RESULTS.extend(
    [
        {
            "status": "오류",
            "product_group_id": product_group_id,
            "product_id": product_id,
            "error_field": "카테고리 오류",
            "reason": reason,
            "recommendation": "허용된 카테고리 값으로 수정하세요.",
            "risk_level": "중간",
        }
        for product_group_id, product_id, reason in (
            ("G001", "P003", "카테고리 'ACCESSORY'는 허용된 카테고리가 아닙니다."),
            ("G002", "P005", "카테고리 'bottom'는 허용된 카테고리가 아닙니다."),
            ("G003", "P006", "카테고리 'ACCESSORY'는 허용된 카테고리가 아닙니다."),
        )
    ]
)
GROUP_CATEGORY_RESULTS.append(
    {
        "status": "주의",
        "product_group_id": "G001",
        "product_id": "P003",
        "error_field": "상품명·카테고리 불일치",
        "reason": (
            "상품명에서 '티셔츠'가 확인되어 상의 상품으로 추정되지만 "
            "현재 카테고리는 'accessory'입니다."
        ),
        "recommendation": (
            "상품명과 카테고리를 확인하고 올바른 카테고리로 수정하십시오."
        ),
        "risk_level": "중간",
    }
)


def make_create_response(*, created):
    return {
        "inspection_run_id": 10,
        "created": created,
        "summary": {
            "total_products": 6,
            "total_issues": 7,
            "error_count": 6,
            "warning_count": 1,
        },
        "results": GROUP_CATEGORY_RESULTS,
    }


def make_detail_response():
    return {
        **make_create_response(created=True),
        "source_filename": "group_category_consistency_test.csv",
        "created_at": "2026-07-20T12:00:00+09:00",
    }


def make_job_status_response(
    status,
    *,
    created=True,
    inspection_run_id=10,
):
    response = {
        "job_id": JOB_ID,
        "status": status,
        "created": None,
        "inspection_run_id": None,
        "summary": None,
        "error_code": None,
        "message": None,
    }
    if status == "succeeded":
        response.update(
            created=created,
            inspection_run_id=inspection_run_id,
            summary=make_create_response(created=created)["summary"],
        )
    if status == "failed":
        response.update(
            error_code="inspection_failed",
            message="Traceback: redis://secret-internal:6379/0",
        )
    return response


def make_job_submission_response(job_id=JOB_ID):
    return {
        "job_id": job_id,
        "status": "queued",
        "status_url": f"/api/v1/inspection-jobs/{job_id}",
    }


class FakeInspectionApiClient:
    def __init__(
        self,
        *,
        created=True,
        create_error=None,
        async_statuses=None,
        submit_error=None,
        submit_responses=None,
        status_error=None,
        detail_error=None,
        detail_responses=None,
    ):
        self.created = created
        self.create_error = create_error
        self.async_statuses = list(async_statuses or [])
        self.submit_error = submit_error
        self.submit_responses = list(submit_responses or [])
        self.status_error = status_error
        self.detail_error = detail_error
        self.detail_responses = list(detail_responses or [])
        self.create_calls = []
        self.detail_calls = []
        self.submit_calls = []
        self.status_calls = []

    def set_access_token(self, access_token):
        # 로그인 상태 UI 배선을 위한 no-op입니다. 이 fake는 인증 여부를 검증하지 않습니다.
        pass

    def create_inspection(self, **kwargs):
        self.create_calls.append(kwargs)
        if self.create_error is not None:
            raise self.create_error
        return make_create_response(created=self.created)

    def get_inspection_detail(self, inspection_run_id):
        self.detail_calls.append(inspection_run_id)
        if self.detail_responses:
            response = self.detail_responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response
        if self.detail_error is not None:
            raise self.detail_error
        return make_detail_response()

    def submit_inspection_job(self, **kwargs):
        self.submit_calls.append(kwargs)
        if self.submit_responses:
            response = self.submit_responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response
        if self.submit_error is not None:
            raise self.submit_error
        return make_job_submission_response()

    def get_inspection_job(self, job_id):
        self.status_calls.append(job_id)
        if self.status_error is not None:
            raise self.status_error
        if self.async_statuses:
            return self.async_statuses.pop(0)
        return make_job_status_response("queued")

    def list_inspections(self, **params):
        return {"items": [], "total": 0, "limit": params["limit"], "offset": 0}

    def get_inspection_quality_trend(self, **params):
        return {"inspection_version": "13", "items": []}

    def list_etl_profiles(self, **params):
        return {"items": []}

    def list_unknown_size_tokens(self, **params):
        return {"items": []}

    def list_unknown_size_token_products(self, token, *, limit=20):
        return {"token": token, "total": 0, "items": []}

    def get_catalog_vocabulary_coverage(self):
        return {
            "catalog_product_count": 0,
            "color": {
                "non_empty_count": 0,
                "recognized_count": 0,
                "unknown_count": 0,
                "empty_count": 0,
            },
            "size": {
                "non_empty_count": 0,
                "recognized_count": 0,
                "standard_count": 0,
                "numeric_count": 0,
                "unknown_count": 0,
                "empty_count": 0,
            },
        }

    def list_supplier_vocabulary_coverage(self):
        return {"items": []}

    def list_unknown_color_tokens(self, *, limit=20):
        return {"items": []}

    def list_unknown_color_token_products(self, token, *, limit=20):
        return {"token": token, "total": 0, "items": []}

    def get_etl_load_quality_summary(self, **params):
        raise catalogguard_api.CatalogGuardApiConfigurationError("not configured")

    def get_etl_load_quality_trend(self, **params):
        return {"items": []}

    def get_etl_quality_observability_profiles(self):
        return {"items": []}

    def list_etl_loads(self, **params):
        return {"items": [], "total": 0, "limit": 20, "offset": 0}

    def list_catalog_promotions(self, **params):
        return {"items": [], "total": 0, "limit": 20, "offset": 0}

    def list_catalog_promotion_rollbacks(self, **params):
        return {"items": [], "total": 0, "limit": 20, "offset": 0}


def find_widget(widgets, label):
    return next(widget for widget in widgets if widget.label == label)


def find_result_dataframe(app):
    expected_columns = {
        "검수 상태",
        "오류 항목",
        "상품 그룹 ID",
        "상품 ID",
        "오류 이유",
        "수정 권장사항",
        "위험 수준",
    }
    return next(
        dataframe.value
        for dataframe in app.dataframe
        if set(dataframe.value.columns) == expected_columns
    )


def test_app_requires_login_before_rendering_tabs():
    # 로그인 전에는 검수 탭이 아니라 로그인 안내와 사이드바 로그인 폼만 보여야 합니다.
    app = AppTest.from_file("app.py")

    app.run(timeout=10)

    assert len(app.exception) == 0
    assert [title.value for title in app.title] == ["CatalogGuard Lite"]
    assert "좌측 사이드바에서 로그인한 뒤 이용해 주세요." in [
        info.value for info in app.info
    ]
    assert "CSV 입력 템플릿" not in [subheader.value for subheader in app.subheader]
    assert app.file_uploader == []
    assert find_widget(app.button, "로그인") is not None


def test_app_initial_render_without_upload(monkeypatch):
    monkeypatch.delenv("CATALOGGUARD_API_BASE_URL", raising=False)
    app = build_authenticated_app_test("app.py")

    app.run(timeout=10)

    assert len(app.exception) == 0
    assert [title.value for title in app.title] == ["CatalogGuard Lite"]
    assert "CSV 입력 템플릿" in [subheader.value for subheader in app.subheader]
    assert "검수 이력" in [subheader.value for subheader in app.subheader]
    assert [uploader.label for uploader in app.file_uploader] == ["CSV 파일 업로드"]
    assert app.file_uploader[0].proto.max_upload_size_mb == 5
    assert find_widget(app.radio, "검수 방식").value == "즉시 검수"
    assert "검사할 CSV 파일을 업로드해 주세요." in [
        info.value for info in app.info
    ]
    assert "검수 이력 API 주소가 설정되지 않았습니다." in [
        warning.value for warning in app.warning
    ]
    assert app.session_state["history_view_mode"] == "list"
    assert app.session_state["selected_inspection_run_id"] is None
    assert app.session_state["history_offset"] == 0
    assert app.session_state["history_filename_input"] == ""
    assert app.session_state["history_filename_query"] == ""
    assert app.session_state["history_status_input"] == "전체"
    assert app.session_state["history_status_query"] is None


def test_app_upload_masks_account_preview_and_preserves_result_display(monkeypatch):
    csv_bytes = (
        "product_group_id,product_id,product_name,category,color,size,stock,price,image_path,description\n"
        "G-ACCOUNT,P-ACCOUNT,기본 티셔츠,TOP,BLACK,M,10,19900,image.jpg,테스트 계좌 123-456-789012\n"
    ).encode("utf-8")
    response = {
        "inspection_run_id": 10,
        "created": True,
        "summary": {
            "total_products": 1,
            "total_issues": 1,
            "error_count": 0,
            "warning_count": 1,
        },
        "results": [
            {
                "status": "주의",
                "product_group_id": "G-ACCOUNT",
                "product_id": "P-ACCOUNT",
                "error_field": "계좌번호 의심",
                "reason": (
                    "상품 설명에 계좌번호로 의심되는 값 '123-***-***012'이 포함되어 있습니다."
                ),
                "recommendation": "계좌번호가 맞는지 확인하고 개인 금융정보라면 제거하세요.",
                "risk_level": "중간",
            }
        ],
    }
    api_client = FakeInspectionApiClient(
        detail_responses=[{
            **response,
            "source_filename": "account.csv",
            "created_at": "2026-10-17T12:00:00+09:00",
        }]
    )
    monkeypatch.setattr(api_client, "create_inspection", lambda **kwargs: response)
    monkeypatch.setattr(catalogguard_api, "create_catalogguard_api_client", lambda: api_client)
    monkeypatch.setattr(ui_auth, "get_authenticated_api_client", lambda: api_client)
    app = run_authenticated_app_test(timeout=10)

    app.file_uploader[0].upload("account.csv", csv_bytes, "text/csv").run(timeout=10)

    assert len(app.exception) == 0
    preview = app.dataframe[0].value
    assert preview["product_id"].tolist() == ["P-ACCOUNT"]
    assert preview["description"].tolist() == ["테스트 계좌 123-***-***012"]
    assert "123-456-789012" not in preview.to_csv(index=False)

    find_widget(app.button, "검수 실행 및 이력 저장").click().run(timeout=10)

    assert len(app.exception) == 0
    results = find_result_dataframe(app)
    assert results["상품 ID"].tolist() == ["P-ACCOUNT"]
    assert results["오류 이유"].tolist() == [
        "상품 설명에 계좌번호로 의심되는 값 '123-***-***012'이 포함되어 있습니다."
    ]
    assert results["위험 수준"].tolist() == ["중간"]


def test_app_upload_filters_and_downloads_group_category_results(monkeypatch):
    api_client = FakeInspectionApiClient(created=True)
    local_inspection_calls = []
    real_inspect_dataframe = inspection_service.inspect_dataframe

    def spy_inspect_dataframe(dataframe):
        local_inspection_calls.append(dataframe)
        return real_inspect_dataframe(dataframe)

    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        inspection_service,
        "inspect_dataframe",
        spy_inspect_dataframe,
    )
    app = run_authenticated_app_test(timeout=10)

    app.file_uploader[0].upload(
        "group_category_consistency_test.csv",
        GROUP_CATEGORY_TEST_CSV,
        "text/csv",
    ).run(timeout=10)

    assert len(app.exception) == 0
    assert local_inspection_calls == []
    assert api_client.create_calls == []
    assert api_client.submit_calls == []
    assert api_client.detail_calls == []
    assert find_widget(app.button, "검수 실행 및 이력 저장") is not None

    find_widget(app.button, "검수 실행 및 이력 저장").click().run(timeout=10)

    assert len(app.exception) == 0
    assert local_inspection_calls == []
    assert len(api_client.create_calls) == 1
    assert api_client.submit_calls == []
    assert api_client.create_calls[0]["file_content"] == GROUP_CATEGORY_TEST_CSV
    assert api_client.detail_calls == [10]
    assert app.session_state["saved_inspection_run_id"] == 10
    assert app.session_state["current_inspection_created"] is True
    assert app.session_state["current_inspection_detail_response"] == (
        make_detail_response()
    )
    assert "검수 결과를 새 이력으로 저장했습니다. 실행 ID: 10" in [
        success.value for success in app.success
    ]
    metrics = {metric.label: metric.value for metric in app.metric}
    assert metrics == {
        "전체 상태": "오류",
        "전체 상품 수": "6",
        "전체 문제 수": "7",
        "오류 수": "6",
        "주의 수": "1",
    }

    preview = app.dataframe[0].value
    assert preview["product_id"].tolist() == [
        "P001",
        "P002",
        "P003",
        "P004",
        "P005",
        "P006",
    ]
    assert preview["category"].tolist() == [
        "TOP",
        "TOP",
        "ACCESSORY",
        "BOTTOM",
        "bottom",
        "ACCESSORY",
    ]

    results = find_result_dataframe(app)
    category_results = results[
        results["오류 항목"] == "상품 그룹 카테고리 불일치"
    ]
    assert category_results["상품 ID"].tolist() == ["P001", "P002", "P003"]
    assert set(category_results["검수 상태"]) == {"오류"}
    assert set(category_results["위험 수준"]) == {"중간"}
    assert all(
        "'TOP', 'ACCESSORY'" in reason
        for reason in category_results["오류 이유"]
    )
    assert all(
        "product_group_id 또는 category" in recommendation
        for recommendation in category_results["수정 권장사항"]
    )
    assert not any(
        "inconsistent_group_category" in reason
        for reason in results["오류 이유"]
    )
    assert "상품 그룹 카테고리 불일치" in app.selectbox[1].options
    assert not {
        "색상 표기 비표준",
        "사이즈 표기 비표준",
        "상품 옵션 조합 중복",
    } & set(results["오류 항목"])

    find_widget(app.selectbox, "검수 상태").select("오류")
    find_widget(app.button, "필터 적용").click().run(timeout=10)

    assert len(app.exception) == 0
    assert "현재 조건에 맞는 검수 결과: 6건" in [
        caption.value for caption in app.caption
    ]
    assert set(find_result_dataframe(app)["검수 상태"]) == {"오류"}

    find_widget(app.selectbox, "오류 항목").select(
        "상품 그룹 카테고리 불일치"
    )
    find_widget(app.button, "필터 적용").click().run(timeout=10)

    assert len(app.exception) == 0
    assert "현재 조건에 맞는 검수 결과: 3건" in [
        caption.value for caption in app.caption
    ]
    assert find_result_dataframe(app)["상품 ID"].tolist() == [
        "P001",
        "P002",
        "P003",
    ]

    find_widget(app.text_input, "상품 ID 검색").input("P003")
    find_widget(app.button, "필터 적용").click().run(timeout=10)

    assert len(app.exception) == 0
    assert "현재 조건에 맞는 검수 결과: 1건" in [
        caption.value for caption in app.caption
    ]
    assert find_result_dataframe(app)["상품 ID"].tolist() == ["P003"]
    find_widget(app.button, "현재 필터 결과 CSV 준비").click().run(timeout=10)
    result_downloads = [
        download
        for download in app.get("download_button")
        if download.proto.label == "현재 필터 결과 CSV 다운로드"
    ]
    assert len(result_downloads) == 1
    assert result_downloads[0].proto.url.endswith(".csv")
    assert len(api_client.create_calls) == 1
    assert api_client.detail_calls == [10]


def test_app_result_detail_tracks_filtered_rows_and_clears_on_context_changes(monkeypatch):
    detail = copy.deepcopy(make_detail_response())
    detail["results"][2]["reason"] = "문의 qa-user@example.com <b>원문</b>"
    detail["results"][2]["recommendation"] = "문의 010-0000-1234를 삭제하세요."
    second_detail = copy.deepcopy(make_detail_response())
    api_client = FakeInspectionApiClient(detail_responses=[detail, second_detail])
    monkeypatch.setattr(ui_auth, "get_authenticated_api_client", lambda: api_client)

    exported_frames = []
    build_csv = result_exporter.build_validation_result_csv

    def record_export(dataframe):
        exported_frames.append(dataframe.copy())
        return build_csv(dataframe)

    monkeypatch.setattr(result_exporter, "build_validation_result_csv", record_export)
    app = run_authenticated_app_test(timeout=10)
    app.file_uploader[0].upload("products.csv", GROUP_CATEGORY_TEST_CSV, "text/csv").run()
    find_widget(app.button, "검수 실행 및 이력 저장").click().run()
    assert len(find_result_dataframe(app)) == 7
    full_statistics = [frame.value.copy() for frame in app.dataframe[1:4]]

    find_widget(app.button, "현재 필터 결과 CSV 준비").click().run()
    find_widget(app.text_input, "상품 ID 검색").input("p003").run()
    assert len(find_result_dataframe(app)) == 7
    assert exported_frames[-1].equals(find_result_dataframe(app))
    find_widget(app.button, "필터 적용").click().run()
    assert len(find_result_dataframe(app)) == 3
    assert not any(
        item.proto.label == "현재 필터 결과 CSV 다운로드"
        for item in app.get("download_button")
    )
    find_widget(app.button, "현재 필터 결과 CSV 준비").click().run()
    assert exported_frames[-1].equals(find_result_dataframe(app))
    assert exported_frames[-1].iloc[0]["오류 이유"] == "문의 qa*****@example.com <b>원문</b>"
    assert exported_frames[-1].iloc[0]["수정 권장사항"] == "문의 010-****-1234를 삭제하세요."
    csv_text = build_csv(exported_frames[-1]).decode("utf-8-sig")
    assert "qa-user@example.com" not in csv_text
    assert "010-0000-1234" not in csv_text
    assert "010-****-1234" in csv_text
    for expected, frame in zip(full_statistics, app.dataframe[1:4], strict=True):
        assert expected.equals(frame.value)

    selection = find_widget(app.selectbox, "검수 결과 행 선택")
    assert selection.value is None
    selection.set_value(0).run()
    values = [element.value for element in app.text[1:]]
    assert values == [
        "P003", "G001", "오류", "상품 그룹 카테고리 불일치",
        "문의 qa*****@example.com <b>원문</b>", "문의 010-****-1234를 삭제하세요.", "중간",
    ]
    find_widget(app.selectbox, "검수 결과 행 선택").set_value(1).run()
    assert "카테고리 오류" in [element.value for element in app.text]
    assert "문의 qa*****@example.com <b>원문</b>" not in [element.value for element in app.text]

    find_widget(app.selectbox, "검수 상태").select("주의")
    find_widget(app.button, "필터 적용").click().run()
    assert find_widget(app.selectbox, "검수 결과 행 선택").value is None
    assert len(find_result_dataframe(app)) == 1
    find_widget(app.button, "현재 필터 결과 CSV 준비").click().run()
    assert exported_frames[-1].equals(find_result_dataframe(app))
    assert set(find_result_dataframe(app)["검수 상태"]) == {"주의"}
    find_widget(app.selectbox, "오류 항목").select("카테고리 오류")
    find_widget(app.button, "필터 적용").click().run()
    assert any("검수 결과가 없습니다" in element.value for element in app.info)
    assert not any(item.label == "검수 결과 행 선택" for item in app.selectbox)
    assert not any(
        item.proto.label == "현재 필터 결과 CSV 다운로드"
        for item in app.get("download_button")
    )

    # Reset once from no matches, and once with an active detail selection.
    find_widget(app.button, "필터 초기화").click().run()
    find_widget(app.selectbox, "검수 결과 행 선택").set_value(0).run()
    find_widget(app.button, "필터 초기화").click().run()
    assert find_widget(app.selectbox, "검수 상태").value == "전체"
    assert find_widget(app.selectbox, "오류 항목").value == "전체"
    assert find_widget(app.text_input, "상품 ID 검색").value == ""
    assert app.session_state["csv_inspection_result_applied_filters"] == ("전체", "전체", "")
    assert find_widget(app.selectbox, "검수 결과 행 선택").value is None
    assert len(find_result_dataframe(app)) == 7
    assert app.dataframe[0].value["product_id"].tolist() == [
        "P001", "P002", "P003", "P004", "P005", "P006",
    ]
    assert app.session_state["saved_inspection_run_id"] == 10
    assert app.session_state["current_inspection_detail_response"] == detail
    assert app.session_state["auth_current_role"] == "operator"
    assert len(api_client.create_calls) == 1
    assert api_client.detail_calls == [10]
    assert api_client.submit_calls == api_client.status_calls == []

    find_widget(app.selectbox, "검수 결과 행 선택").set_value(2).run()
    app.file_uploader[0].upload("new.csv", GROUP_CATEGORY_TEST_CSV + b"\n", "text/csv").run()
    assert not any(item.label == "검수 결과 행 선택" for item in app.selectbox)
    find_widget(app.button, "검수 실행 및 이력 저장").click().run()
    assert find_widget(app.selectbox, "검수 결과 행 선택").value is None
    assert len(api_client.create_calls) == 2
    assert api_client.detail_calls == [10, 10]
    assert not app.exception


def test_app_invalid_csv_then_clean_inspection(monkeypatch):
    detail = make_detail_response()
    detail["summary"] = {"total_products": 6, "total_issues": 0, "error_count": 0, "warning_count": 0}
    detail["results"] = []
    api_client = FakeInspectionApiClient(detail_responses=[detail])
    monkeypatch.setattr(ui_auth, "get_authenticated_api_client", lambda: api_client)
    app = run_authenticated_app_test(timeout=10)

    app.file_uploader[0].upload("invalid.csv", b"product_id\nP001\n", "text/csv").run()
    assert any("필수 컬럼" in element.value for element in app.error)
    assert not any(item.label == "검수 실행 및 이력 저장" for item in app.button)
    assert api_client.create_calls == []

    app.file_uploader[0].upload("clean.csv", GROUP_CATEGORY_TEST_CSV, "text/csv").run()
    find_widget(app.button, "검수 실행 및 이력 저장").click().run()
    assert {metric.label: metric.value for metric in app.metric} == {
        "전체 상태": "정상", "전체 상품 수": "6", "전체 문제 수": "0", "오류 수": "0", "주의 수": "0",
    }
    assert any("발견된 문제가 없습니다" in element.value for element in app.success)
    assert not any(item.label == "검수 결과 행 선택" for item in app.selectbox)
    assert not app.exception


def test_app_background_job_posts_once_refreshes_with_get_and_reuses_result_ui(
    monkeypatch,
):
    api_client = FakeInspectionApiClient(
        async_statuses=[
            make_job_status_response("running"),
            make_job_status_response("succeeded"),
        ]
    )
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)
    find_widget(app.radio, "검수 방식").set_value("백그라운드 검수").run(
        timeout=10
    )
    assert app.file_uploader[0].proto.max_upload_size_mb == 5
    app.file_uploader[0].upload(
        "group_category_consistency_test.csv",
        GROUP_CATEGORY_TEST_CSV,
        "text/csv",
    ).run(timeout=10)

    find_widget(app.button, "백그라운드 검수 시작").click().run(timeout=10)

    assert len(api_client.submit_calls) == 1
    assert api_client.create_calls == []
    assert api_client.status_calls == []
    assert app.session_state["async_job_id"] == JOB_ID
    assert app.session_state["async_job_status"] == "queued"
    assert "검수 작업이 대기 중입니다." in [info.value for info in app.info]

    app.run(timeout=10)
    assert len(api_client.submit_calls) == 1
    assert api_client.status_calls == []

    find_widget(app.button, "상태 새로고침").click().run(timeout=10)
    assert len(api_client.submit_calls) == 1
    assert api_client.status_calls == [JOB_ID]
    assert app.session_state["async_job_status"] == "running"
    assert "상품 데이터를 검수하고 있습니다." in [info.value for info in app.info]

    find_widget(app.button, "상태 새로고침").click().run(timeout=10)
    assert len(api_client.submit_calls) == 1
    assert api_client.status_calls == [JOB_ID, JOB_ID]
    assert api_client.detail_calls == [10]
    assert app.session_state["async_job_status"] == "succeeded"
    assert app.session_state["saved_inspection_run_id"] == 10
    assert "검수가 완료되었습니다." in [success.value for success in app.success]
    assert {metric.label: metric.value for metric in app.metric} == {
        "전체 상태": "오류",
        "전체 상품 수": "6",
        "전체 문제 수": "7",
        "오류 수": "6",
        "주의 수": "1",
    }

    app.run(timeout=10)
    assert len(api_client.submit_calls) == 1
    assert api_client.status_calls == [JOB_ID, JOB_ID]
    assert api_client.detail_calls == [10]

    find_widget(app.selectbox, "검수 결과 행 선택").set_value(0).run()
    find_widget(app.button, "필터 초기화").click().run()
    assert find_widget(app.selectbox, "검수 결과 행 선택").value is None
    assert app.session_state["async_job_id"] == JOB_ID
    assert app.session_state["async_job_status"] == "succeeded"
    assert app.session_state["saved_inspection_run_id"] == 10
    assert len(find_result_dataframe(app)) == 7
    assert len(api_client.submit_calls) == 1
    assert api_client.status_calls == [JOB_ID, JOB_ID]
    assert api_client.detail_calls == [10]


def test_app_offers_correction_worksheet_for_source_identified_results(monkeypatch):
    detail_response = make_detail_response()
    detail_response["results"] = [
        {
            **GROUP_CATEGORY_RESULTS[0],
            "source_row_number": 2,
        },
        {
            **GROUP_CATEGORY_RESULTS[1],
            "source_row_number": 2,
        },
        {
            **GROUP_CATEGORY_RESULTS[3],
            "source_row_number": 5,
        },
    ]
    detail_response["summary"] = {
        "total_products": 2,
        "total_issues": 3,
        "error_count": 3,
        "warning_count": 0,
    }
    api_client = FakeInspectionApiClient(detail_responses=[detail_response])
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)

    app.file_uploader[0].upload(
        "group_category_consistency_test.csv",
        GROUP_CATEGORY_TEST_CSV,
        "text/csv",
    ).run(timeout=10)
    find_widget(app.button, "검수 실행 및 이력 저장").click().run(timeout=10)

    worksheet_downloads = [
        download
        for download in app.get("download_button")
        if download.proto.label == "수정 작업표 CSV 다운로드"
    ]
    assert len(app.exception) == 0
    assert len(worksheet_downloads) == 1
    assert worksheet_downloads[0].proto.url.endswith(".csv")
    assert "검수 오류와 수정 권장사항을 원본 논리 행별로 정리한 작업용 CSV입니다." in [
        caption.value for caption in app.caption
    ]


def test_app_reinspection_requires_manual_corrected_upload_then_uses_existing_comparison(
    monkeypatch,
):
    detail_response = make_detail_response()
    detail_response["results"] = [
        {**result, "source_row_number": index + 2}
        for index, result in enumerate(detail_response["results"])
    ]
    api_client = FakeInspectionApiClient(detail_responses=[detail_response])
    comparison_calls = []
    api_client.get_inspection_comparison = lambda base, target: (
        comparison_calls.append((base, target))
        or {
            "base_run": {
                "inspection_run_id": base,
                "source_filename": "before.csv",
                "inspection_version": "14",
            },
            "target_run": {
                "inspection_run_id": target,
                "source_filename": "corrected.csv",
                "inspection_version": "14",
            },
            "summary_delta": {
                "total_products_delta": 0,
                "total_issues_delta": 0,
                "error_count_delta": 0,
                "warning_count_delta": 0,
            },
            "common_issue_count": 1,
            "base_only_issue_count": 0,
            "target_only_issue_count": 0,
            "changed_items": [],
            "error_field_comparisons": [],
        }
    )
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = build_authenticated_app_test("app.py")
    app.session_state["reinspection_base_run_id"] = 101
    app.run(timeout=10)

    assert len(app.exception) == 0
    assert [uploader.label for uploader in app.file_uploader] == [
        "수정한 상품 CSV 파일 업로드"
    ]
    assert app.file_uploader[0].proto.max_upload_size_mb == 5
    assert api_client.create_calls == []
    assert "Correction Worksheet가 아니라 수정한 원본 상품 CSV를 직접 선택해 다시 검수합니다." in [
        caption.value for caption in app.caption
    ]

    app.file_uploader[0].upload(
        "corrected-products.csv",
        GROUP_CATEGORY_TEST_CSV,
        "text/csv",
    ).run(timeout=10)
    find_widget(app.button, "검수 실행 및 이력 저장").click().run(timeout=10)

    assert app.session_state["reinspection_base_run_id"] == 101
    assert app.session_state["reinspection_target_run_id"] == 10
    assert comparison_calls == []

    find_widget(app.button, "이전 결과와 비교").click().run(timeout=10)

    assert comparison_calls == [(101, 10)]
    assert len(app.exception) == 0


def test_app_renders_copilot_answer_and_evidence_for_current_run(monkeypatch):
    detail_response = make_detail_response()
    detail_response["results"] = [
        {**result, "source_row_number": index + 2}
        for index, result in enumerate(detail_response["results"])
    ]
    api_client = FakeInspectionApiClient(detail_responses=[detail_response])
    copilot_calls = []
    api_client.ask_inspection_copilot = lambda **kwargs: (
        copilot_calls.append(kwargs)
        or {
            "answer": "오류부터 확인하세요.",
            "evidence": [
                {
                    "run_id": 10,
                    "source_row_number": 2,
                    "rule_codes": ["필수 값 누락"],
                    "comparison_run_ids": [],
                }
            ],
            "limitations": ["저장된 검수 결과만 설명합니다."],
        }
    )
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)
    app.file_uploader[0].upload(
        "group_category_consistency_test.csv",
        GROUP_CATEGORY_TEST_CSV,
        "text/csv",
    ).run(timeout=10)
    find_widget(app.button, "검수 실행 및 이력 저장").click().run(timeout=10)

    find_widget(app.text_area, "Copilot 질문").input("무엇부터 확인하면 돼?").run(
        timeout=10
    )
    find_widget(app.button, "Copilot에게 질문").click().run(timeout=10)

    assert copilot_calls == [
        {
            "question": "무엇부터 확인하면 돼?",
            "current_run_id": 10,
            "baseline_run_id": None,
            "target_run_id": None,
        }
    ]
    assert len(app.exception) == 0


def test_app_blocks_correction_worksheet_without_complete_source_identity(monkeypatch):
    api_client = FakeInspectionApiClient()
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)

    app.file_uploader[0].upload(
        "group_category_consistency_test.csv",
        GROUP_CATEGORY_TEST_CSV,
        "text/csv",
    ).run(timeout=10)
    find_widget(app.button, "검수 실행 및 이력 저장").click().run(timeout=10)

    assert len(app.exception) == 0
    assert not [
        download
        for download in app.get("download_button")
        if download.proto.label == "수정 작업표 CSV 다운로드"
    ]
    assert "이전 검수 이력은 원본 행 식별 정보가 없어 수정 작업표를 제공할 수 없습니다." in [
        info.value for info in app.info
    ]


def test_app_background_duplicate_result_preserves_created_false(monkeypatch):
    api_client = FakeInspectionApiClient(
        created=False,
        async_statuses=[make_job_status_response("succeeded", created=False)],
    )
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)
    find_widget(app.radio, "검수 방식").set_value("백그라운드 검수").run(
        timeout=10
    )
    app.file_uploader[0].upload(
        "products.csv", GROUP_CATEGORY_TEST_CSV, "text/csv"
    ).run(timeout=10)
    find_widget(app.button, "백그라운드 검수 시작").click().run(timeout=10)
    find_widget(app.button, "상태 새로고침").click().run(timeout=10)

    assert app.session_state["current_inspection_created"] is False
    assert "이미 검수한 동일 파일이므로 기존 검수 결과를 불러왔습니다. 실행 ID: 10" in [
        info.value for info in app.info
    ]
    assert len(api_client.submit_calls) == 1


def test_app_background_failed_job_hides_internal_error_and_keeps_sync_available(
    monkeypatch,
):
    api_client = FakeInspectionApiClient(
        async_statuses=[make_job_status_response("failed")]
    )
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)
    find_widget(app.radio, "검수 방식").set_value("백그라운드 검수").run(
        timeout=10
    )
    app.file_uploader[0].upload(
        "products.csv", GROUP_CATEGORY_TEST_CSV, "text/csv"
    ).run(timeout=10)
    find_widget(app.button, "백그라운드 검수 시작").click().run(timeout=10)
    find_widget(app.button, "상태 새로고침").click().run(timeout=10)

    displayed_errors = [error.value for error in app.error]
    assert "검수 처리 중 오류가 발생했습니다." in displayed_errors
    assert all("Traceback" not in message for message in displayed_errors)
    assert all("redis://" not in message for message in displayed_errors)

    find_widget(app.radio, "검수 방식").set_value("즉시 검수").run(timeout=10)
    assert find_widget(app.button, "검수 실행 및 이력 저장") is not None
    assert "async_job_id" not in app.session_state


def test_app_background_failed_job_can_be_resubmitted_only_by_user_click(monkeypatch):
    api_client = FakeInspectionApiClient(
        async_statuses=[make_job_status_response("failed")],
        submit_responses=[
            make_job_submission_response(JOB_ID),
            make_job_submission_response(SECOND_JOB_ID),
        ],
    )
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)
    find_widget(app.radio, "검수 방식").set_value("백그라운드 검수").run(
        timeout=10
    )
    app.file_uploader[0].upload(
        "products.csv", GROUP_CATEGORY_TEST_CSV, "text/csv"
    ).run(timeout=10)
    find_widget(app.button, "백그라운드 검수 시작").click().run(timeout=10)
    find_widget(app.button, "상태 새로고침").click().run(timeout=10)

    app.run(timeout=10)
    assert len(api_client.submit_calls) == 1
    assert app.session_state["async_job_id"] == JOB_ID

    find_widget(app.button, "백그라운드 검수 다시 시도").click().run(timeout=10)

    assert len(api_client.submit_calls) == 2
    assert app.session_state["async_job_id"] == SECOND_JOB_ID
    assert app.session_state["async_job_status"] == "queued"

    app.run(timeout=10)
    assert len(api_client.submit_calls) == 2


def test_app_new_upload_clears_background_job_state(monkeypatch):
    api_client = FakeInspectionApiClient()
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)
    find_widget(app.radio, "검수 방식").set_value("백그라운드 검수").run(
        timeout=10
    )
    app.file_uploader[0].upload(
        "first.csv", GROUP_CATEGORY_TEST_CSV, "text/csv"
    ).run(timeout=10)
    find_widget(app.button, "백그라운드 검수 시작").click().run(timeout=10)
    assert app.session_state["async_job_id"] == JOB_ID

    second_csv = GROUP_CATEGORY_TEST_CSV.replace(b"P006", b"P007")
    app.file_uploader[0].upload("first.csv", second_csv, "text/csv").run(
        timeout=10
    )

    assert "async_job_id" not in app.session_state
    assert "async_job_status" not in app.session_state
    assert len(api_client.submit_calls) == 1
    assert find_widget(app.button, "백그라운드 검수 시작") is not None


def test_app_background_submission_error_is_safe_and_does_not_store_job(monkeypatch):
    api_client = FakeInspectionApiClient(
        submit_error=catalogguard_api.CatalogGuardApiConnectionError(
            "redis://secret-internal:6379/0"
        )
    )
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)
    find_widget(app.radio, "검수 방식").set_value("백그라운드 검수").run(
        timeout=10
    )
    app.file_uploader[0].upload(
        "products.csv", GROUP_CATEGORY_TEST_CSV, "text/csv"
    ).run(timeout=10)
    find_widget(app.button, "백그라운드 검수 시작").click().run(timeout=10)

    displayed = [error.value for error in app.error]
    assert "백그라운드 검수 서비스를 사용할 수 없습니다." in displayed
    assert all("redis://" not in message for message in displayed)
    assert "async_job_id" not in app.session_state
    assert len(api_client.submit_calls) == 1


def test_app_background_status_error_keeps_job_without_reposting(monkeypatch):
    api_client = FakeInspectionApiClient(
        status_error=catalogguard_api.CatalogGuardApiResponseError(
            "Traceback: secret"
        )
    )
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)
    find_widget(app.radio, "검수 방식").set_value("백그라운드 검수").run(
        timeout=10
    )
    app.file_uploader[0].upload(
        "products.csv", GROUP_CATEGORY_TEST_CSV, "text/csv"
    ).run(timeout=10)
    find_widget(app.button, "백그라운드 검수 시작").click().run(timeout=10)
    find_widget(app.button, "상태 새로고침").click().run(timeout=10)

    displayed = [error.value for error in app.error]
    assert "작업 상태를 확인할 수 없습니다." in displayed
    assert all("Traceback" not in message for message in displayed)
    assert app.session_state["async_job_id"] == JOB_ID
    assert len(api_client.submit_calls) == 1
    assert api_client.status_calls == [JOB_ID]


def test_app_background_missing_run_id_is_reported_without_detail_request(monkeypatch):
    api_client = FakeInspectionApiClient(
        async_statuses=[
            make_job_status_response("succeeded", inspection_run_id=None)
        ]
    )
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)
    find_widget(app.radio, "검수 방식").set_value("백그라운드 검수").run(
        timeout=10
    )
    app.file_uploader[0].upload(
        "products.csv", GROUP_CATEGORY_TEST_CSV, "text/csv"
    ).run(timeout=10)
    find_widget(app.button, "백그라운드 검수 시작").click().run(timeout=10)
    find_widget(app.button, "상태 새로고침").click().run(timeout=10)

    assert "완료된 검수 결과를 불러올 수 없습니다." in [
        error.value for error in app.error
    ]
    assert api_client.detail_calls == []
    assert "saved_inspection_run_id" not in app.session_state


def test_app_background_detail_retry_only_repeats_detail_get(monkeypatch):
    api_client = FakeInspectionApiClient(
        async_statuses=[
            make_job_status_response("succeeded"),
            make_job_status_response("succeeded"),
        ],
        detail_responses=[
            catalogguard_api.CatalogGuardApiResponseError(
                "postgresql://secret-internal/catalog"
            ),
            make_detail_response(),
        ],
    )
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)
    find_widget(app.radio, "검수 방식").set_value("백그라운드 검수").run(
        timeout=10
    )
    app.file_uploader[0].upload(
        "products.csv", GROUP_CATEGORY_TEST_CSV, "text/csv"
    ).run(timeout=10)
    find_widget(app.button, "백그라운드 검수 시작").click().run(timeout=10)
    find_widget(app.button, "상태 새로고침").click().run(timeout=10)

    displayed = [error.value for error in app.error]
    assert "완료된 검수 결과를 불러올 수 없습니다." in displayed
    assert all("postgresql://" not in message for message in displayed)
    assert api_client.detail_calls == [10]
    assert api_client.status_calls == [JOB_ID]
    assert app.session_state["async_job_id"] == JOB_ID
    assert app.session_state["async_job_response"]["inspection_run_id"] == 10
    assert find_widget(app.button, "결과 다시 불러오기") is not None

    find_widget(app.button, "결과 다시 불러오기").click().run(timeout=10)

    assert len(api_client.submit_calls) == 1
    assert api_client.status_calls == [JOB_ID]
    assert api_client.detail_calls == [10, 10]
    assert app.session_state["saved_inspection_run_id"] == 10
    assert "async_job_error" not in app.session_state


def test_app_background_detail_not_found_preserves_completed_job(monkeypatch):
    api_client = FakeInspectionApiClient(
        async_statuses=[make_job_status_response("succeeded")],
        detail_responses=[
            catalogguard_api.InspectionNotFoundError("missing detail")
        ],
    )
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)
    find_widget(app.radio, "검수 방식").set_value("백그라운드 검수").run(
        timeout=10
    )
    app.file_uploader[0].upload(
        "products.csv", GROUP_CATEGORY_TEST_CSV, "text/csv"
    ).run(timeout=10)
    find_widget(app.button, "백그라운드 검수 시작").click().run(timeout=10)
    find_widget(app.button, "상태 새로고침").click().run(timeout=10)

    assert app.session_state["async_job_id"] == JOB_ID
    assert app.session_state["async_job_status"] == "succeeded"
    assert app.session_state["async_job_response"]["inspection_run_id"] == 10
    assert find_widget(app.button, "결과 다시 불러오기") is not None


def test_app_inspection_mode_round_trip_does_not_call_any_inspection_api(monkeypatch):
    api_client = FakeInspectionApiClient()
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)
    app.file_uploader[0].upload(
        "products.csv", GROUP_CATEGORY_TEST_CSV, "text/csv"
    ).run(timeout=10)

    find_widget(app.radio, "검수 방식").set_value("백그라운드 검수").run(
        timeout=10
    )
    find_widget(app.radio, "검수 방식").set_value("즉시 검수").run(timeout=10)
    find_widget(app.radio, "검수 방식").set_value("백그라운드 검수").run(
        timeout=10
    )

    assert api_client.create_calls == []
    assert api_client.submit_calls == []
    assert api_client.status_calls == []
    assert api_client.detail_calls == []
    assert "async_job_id" not in app.session_state
    assert find_widget(app.button, "백그라운드 검수 시작") is not None


def test_app_duplicate_upload_loads_existing_server_result(monkeypatch):
    api_client = FakeInspectionApiClient(created=False)
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)

    app.file_uploader[0].upload(
        "group_category_consistency_test.csv",
        GROUP_CATEGORY_TEST_CSV,
        "text/csv",
    ).run(timeout=10)
    find_widget(app.button, "검수 실행 및 이력 저장").click().run(timeout=10)

    assert len(api_client.create_calls) == 1
    assert api_client.detail_calls == [10]
    assert app.session_state["current_inspection_created"] is False
    assert (
        "이미 검수한 동일 파일이므로 기존 검수 결과를 불러왔습니다. "
        "실행 ID: 10"
    ) in [info.value for info in app.info]
    assert len(find_result_dataframe(app)) == 7


def test_app_new_upload_clears_previous_server_result(monkeypatch):
    api_client = FakeInspectionApiClient(created=True)
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)
    app.file_uploader[0].upload(
        "first.csv",
        GROUP_CATEGORY_TEST_CSV,
        "text/csv",
    ).run(timeout=10)
    find_widget(app.button, "검수 실행 및 이력 저장").click().run(timeout=10)
    assert app.session_state["saved_inspection_run_id"] == 10

    second_csv = GROUP_CATEGORY_TEST_CSV.replace(b"P006", b"P007")
    app.file_uploader[0].upload(
        "second.csv",
        second_csv,
        "text/csv",
    ).run(timeout=10)

    assert "saved_inspection_run_id" not in app.session_state
    assert "current_inspection_detail_response" not in app.session_state
    assert all(metric.label != "전체 문제 수" for metric in app.metric)


def test_app_api_error_does_not_show_stale_success_result(monkeypatch):
    api_client = FakeInspectionApiClient(
        create_error=catalogguard_api.CatalogGuardApiResponseError(
            "bad request",
            request_id=VALID_REQUEST_ID,
        )
    )
    monkeypatch.setattr(
        catalogguard_api,
        "create_catalogguard_api_client",
        lambda: api_client,
    )
    monkeypatch.setattr(
        ui_auth,
        "get_authenticated_api_client",
        lambda: api_client,
    )
    app = run_authenticated_app_test(timeout=10)
    app.file_uploader[0].upload(
        "invalid.csv",
        GROUP_CATEGORY_TEST_CSV,
        "text/csv",
    ).run(timeout=10)
    find_widget(app.button, "검수 실행 및 이력 저장").click().run(timeout=10)

    assert len(app.exception) == 0
    assert len(api_client.create_calls) == 1
    assert api_client.detail_calls == []
    assert "검수를 완료하지 못했습니다." in [error.value for error in app.error]
    assert any(VALID_REQUEST_ID in caption.value for caption in app.caption)
    assert "saved_inspection_run_id" not in app.session_state
    assert "current_inspection_detail_response" not in app.session_state
    assert all(metric.label != "전체 문제 수" for metric in app.metric)


@pytest.mark.parametrize("background", [False, True])
def test_legacy_privacy_cached_and_async_results_are_masked_at_display(monkeypatch, background):
    raw = "계좌 123-456-789012 qa-user@example.com 010-0000-0000 000000-3000000"
    masked = "계좌 123-***-***012 qa*****@example.com 010-****-0000 000000-*******"
    detail = copy.deepcopy(make_detail_response())
    detail["results"][0]["reason"] = raw
    detail["results"][0]["source_row_number"] = 24
    before = copy.deepcopy(detail)
    api_client = FakeInspectionApiClient(
        detail_responses=[detail], async_statuses=[make_job_status_response("succeeded")],
    )
    monkeypatch.setattr(api_client, "create_inspection", lambda **kwargs: detail)
    monkeypatch.setattr(catalogguard_api, "create_catalogguard_api_client", lambda: api_client)
    monkeypatch.setattr(ui_auth, "get_authenticated_api_client", lambda: api_client)
    app = run_authenticated_app_test(timeout=10)
    if background:
        find_widget(app.radio, "검수 방식").set_value("백그라운드 검수").run(timeout=10)
    app.file_uploader[0].upload("products.csv", GROUP_CATEGORY_TEST_CSV, "text/csv").run(timeout=10)
    if background:
        find_widget(app.button, "백그라운드 검수 시작").click().run(timeout=10)
        find_widget(app.button, "상태 새로고침").click().run(timeout=10)
    else:
        find_widget(app.button, "검수 실행 및 이력 저장").click().run(timeout=10)
    assert len(app.exception) == 0
    assert find_result_dataframe(app)["오류 이유"].tolist()[0] == masked
    cached_before = copy.deepcopy(app.session_state["current_inspection_detail_response"])
    detail_calls = list(api_client.detail_calls)
    app.run(timeout=10)
    assert len(app.exception) == 0
    assert find_result_dataframe(app)["오류 이유"].tolist()[0] == masked
    assert app.session_state["current_inspection_detail_response"] == cached_before
    assert cached_before["results"][0]["reason"] == raw
    assert api_client.detail_calls == detail_calls
    assert detail == before
