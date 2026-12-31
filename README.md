# CatalogGuard Lite

CatalogGuard Lite는 공급사 상품 CSV의 가격·재고·분류 오류를 찾고, 운영 상품에 반영하기 전에 변경 내용을 확인할 수 있는 데이터 품질 도구입니다.
FastAPI와 PostgreSQL로 검수·적재 이력을 관리하고, 운영 담당자는 Streamlit에서 상품 변경을 승인하거나 이전 반영을 되돌릴 수 있습니다.

## 시연

![검수 요약. 합성 상품 10개에서 오류 23건, 주의 21건](docs/images/portfolio/catalogguard-inspection-summary.png)

*기준 main의 실제 로컬 실행 화면. 합성 상품 10개에서 오류 23건과 주의 21건을 확인했습니다.*

[필터·결과 표·CSV 다운로드가 포함된 전체 화면](docs/images/portfolio/catalogguard-inspection-full.png) · [시연 검증 기록](docs/mvp_validation.md#2026-12-31-기준-main-격리-시연)

[3분 Quick Demo](docs/demo_runbook.md#a-3-minute-quick-demo)에서 합성 공급사 데이터의 품질 요약, Reject 상세, 상품 반영 미리보기와 롤백 흐름을 따라갈 수 있습니다.
별도로 [비동기 CSV ETL 시연](docs/demo_runbook.md#e-optional-비동기-웹-csv-etl)에서 작업 제출부터 적재 배치 상세 확인까지 안내합니다.

## 핵심 기능

### 규칙 기반 상품 CSV 검수

가격·할인가, 재고, 분류, 표준화 규칙을 적용하고 상품 행별 이슈와 요약을 보여 줍니다.
검수 결과를 저장해 이력을 조회하고, 적용된 화면 필터 기준으로 결과 CSV를 준비할 수 있습니다.
[검수 서비스](core/inspection_service.py#L48) · [규칙 회귀 테스트](tests/quality/test_rule_quality_golden.py#L423)

### 공급사 ETL과 중복 적재 방어

프로필에 따라 공급사 CSV를 표준화합니다. 변환에 성공한 행은 PostgreSQL staging에 적재하고, 실패한 행은 Reject로 기록합니다.
입력 파일 SHA-256·프로필명·프로필 버전으로 기존 배치를 찾습니다. 저장된 프로필 정의와 새 정의의 SHA-256이 모두 있고 서로 다르면 적재를 거부합니다. 레거시 해시 누락은 이 불일치 조건에 해당하지 않습니다. [정의 비교](etl/db_loader.py#L225)
상품 품질 검수는 별도 단계입니다. staging에 적재된 상품도 할인가가 정가를 초과하면 검수 이슈가 될 수 있습니다.
[적재 배치 식별 로직](etl/db_loader.py#L405) · [중복 적재 회귀 테스트](tests/test_etl_db_loader.py#L438) · [검증 예시](docs/mvp_validation.md#etl과-상품-품질-검수의-관계)

### Redis·Celery 기반 비동기 CSV ETL

Streamlit의 비동기 ETL은 기본 비활성화입니다. 시연 전용 Streamlit 프로세스에 `CATALOGGUARD_ASYNC_ETL_ENABLED=true`를 설정하면 제출 UI를 사용할 수 있습니다. FastAPI가 접수한 작업은 작업 ID로 조회합니다. [UI 설정](config/settings.py#L247)
Redis는 작업 전달용 broker입니다. Celery Worker는 API가 공유 볼륨에 저장한 업로드를 읽고 ETL을 실행합니다. 작업 상태와 적재 배치 연결은 PostgreSQL에 저장합니다.
[작업 접수·조회 API](api/routes/etl_loads.py#L1412) · [작업 서비스](services/etl_job_service.py#L61) · [ETL Worker](workers/etl_tasks.py#L59)

### 승인 기반 상품 반영과 롤백

staging 배치의 변경 미리보기를 확인한 뒤 operator가 상품 반영을 승인합니다.
롤백에도 별도 미리보기와 확인 절차가 있으며, 반영과 롤백의 변경 내역은 Audit으로 남습니다.
- 반영 — [Preview API](api/routes/etl_loads.py#L1998) · [실행 API](api/routes/etl_loads.py#L2024)
- 롤백 — [Preview API](api/routes/etl_loads.py#L2146) · [실행 API](api/routes/etl_loads.py#L2157)
- [상품 반영·롤백 설계](docs/catalog_promotion_design.md)

## 기술 스택

| 역할 | 기술과 책임 |
| --- | --- |
| 웹 화면 | Streamlit에서 CSV 업로드, 검수 결과, ETL 배치 조회, 반영·롤백 확인을 제공 |
| API | Python·FastAPI에서 요청 검증, 역할별 접근 제어, 작업 접수·조회 처리 |
| 데이터 저장 | PostgreSQL·SQLAlchemy로 검수 결과, ETL 작업·배치, 상품과 Audit 저장. Alembic으로 스키마 관리 |
| 비동기 처리 | Redis broker를 통해 작업을 전달하고 Celery Worker에서 ETL 실행 |
| 로컬 실행·자동 검증 | Docker Compose로 백엔드 구성, GitHub Actions에서 pytest·Chromium과 구성 검증 실행 |

## 시스템 아키텍처

```mermaid
---
config:
  flowchart:
    nodeSpacing: 14
    rankSpacing: 28
---
flowchart TB
    UI["Streamlit"] --> API["FastAPI"]
    API --> Inspect["규칙 검수"]
    API --> Redis["Redis broker"] --> Worker["Celery Worker"]
    API -. "공유 업로드" .-> Worker
    Worker --> Stage["staging · Reject"] --> DB[("PostgreSQL")]
    API --> DB
    Worker --> DB
    Inspect --> DB
    API --> Change["반영·롤백"]
    Change <-->|"상품·Audit"| DB
```

일반 상품 검수는 상품 규칙과 검수 결과를 다룹니다. 비동기 ETL은 공급사 형식을 변환하고 적재 배치를 만듭니다.
점선은 API와 Worker가 공유하는 `INSPECTION_JOB_DIR` 볼륨을 나타냅니다. 로컬 Compose에서 두 서비스가 `/shared/inspection-jobs`에 같은 볼륨을 마운트합니다. 작업 ID와 적재 배치 ID는 별도로 확인합니다. [로컬 Compose](compose.local.yaml#L34)

## 핵심 구현 및 문제 해결

### 검수 저장 중 SQLAlchemy 트랜잭션 충돌

- **문제·원인** — 신규 CSV 저장에서 중복 사전 조회가 같은 세션의 트랜잭션을 먼저 열어, 저장 함수의 명시적 트랜잭션 시작과 충돌했습니다.
- **해결** — 빠른 중복 조회에 별도 세션을 사용하고, 최종 중복 확인과 저장은 기존 저장 트랜잭션에 둡니다.
- **검증** — PostgreSQL 회귀 테스트에서 신규 저장, 중복 재사용, 저장 실패 시 변경 롤백을 검사합니다. [수정 커밋](https://github.com/psy0635-ctrl/catalogguard-lite/commit/488bbd18fcefbb475be24dbcaf308e73d73bd4fb) · [회귀 테스트](tests/test_api_inspections_transaction_regression.py#L171)

### 화면 필터와 다운로드 CSV의 행 불일치

- **문제·원인** — 검색 변경 뒤 화면과 다운로드 데이터가 서로 다른 필터 상태를 참조해, 화면 3행과 CSV 7행의 불일치가 재현됐습니다.
- **해결** — 적용된 필터를 기준으로 화면을 그리며, CSV 준비 단계에서 같은 결과 행을 사용하도록 상태를 정리했습니다.
- **검증** — Fake API·합성 CSV로 화면과 다운로드 데이터의 일치 여부를 검사했습니다. [PR #161](https://github.com/psy0635-ctrl/catalogguard-lite/pull/161) · [화면 회귀 테스트](tests/test_app_smoke.py#L391)

### PostgreSQL 조회 실행 계획과 깊은 OFFSET 비용

- **문제·원인** — 깊은 페이지를 조회하면 PostgreSQL이 OFFSET 이전의 행을 읽고 버리는 데 비용이 듭니다.
- **분석·판단** — `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`으로 합성 데이터 10,000건을 warm-cache에서 측정했습니다. OFFSET 0→5,000에서 shared buffer hit는 4→114(28.5배)였습니다. 운영 성능은 측정하지 않았습니다.
- **후속 판단** — 기존 인덱스로 keyset 조회를 별도 실험했습니다. 새 인덱스 추가와 서비스의 keyset pagination 적용은 보류했습니다.
- **검증** — 쿼리 실행 계획, 상세 조회의 SELECT 횟수, 깊은 OFFSET의 버퍼 비용을 회귀 테스트에 포함했습니다. [분석 문서](docs/sql_performance_analysis.md) · [OFFSET 회귀 테스트](tests/performance/test_inspection_query_performance.py#L284)

## 검증 결과

| 기준 | 환경과 결과 |
| --- | --- |
| `049f976b…` · main push | GitHub Actions 5/5 성공. `test`, `browser-e2e`, `airflow-smoke`, `kubernetes-smoke`, `terraform-validate`. [실행 기록](https://github.com/psy0635-ctrl/catalogguard-lite/actions/runs/50445000738) |
| `a6e24dde…` · 이전 main push | 해당 실행의 기본 pytest **3,953 passed / 19 skipped / 23 deselected**. [실행 기록](https://github.com/psy0635-ctrl/catalogguard-lite/actions/runs/50059471380) |
| `a6e24dde…` · 기존 격리 로컬 검증 | 실제 FastAPI·Redis·Celery·PostgreSQL·Streamlit과 Chromium에서 합성 CSV 4행 중 **staging 2행·Reject 2행**. 동일 입력과 프로필 버전 재제출 후 **작업 2개·적재 배치 1개**. [기록](https://github.com/psy0635-ctrl/catalogguard-lite/blob/049f976b43c6eae6b5d3d84936acdf83760fc440/README.md#2026-12-18-코드-기준과-검증) |
| PR #158 · Chromium | 실제 FastAPI와 제어된 작업 전달로 브라우저의 제출·상태 조회·배치 상세 경로를 검증. [PR #158](https://github.com/psy0635-ctrl/catalogguard-lite/pull/158) · [작업 전달 설정](tests/e2e/etl_browser_api.py) |
| PR #161 · 화면 회귀 | Fake API와 합성 CSV로 적용 필터, CSV 준비·다운로드, 상세 선택을 검증. [PR #161](https://github.com/psy0635-ctrl/catalogguard-lite/pull/161) |

**이번 격리 로컬 시연(기준 main)** — 1440px와 390px에서 오류 필터의 표와 다운로드 CSV가 각각 23행이었습니다. 별도 비동기 ETL 합성 파일은 입력 4행·정상 적재 2행·Reject 2행이었으며 PostgreSQL에서 서로 다른 두 작업이 같은 배치에 연결된 것을 확인했습니다. [시연 검증 기록](docs/mvp_validation.md#2026-12-31-기준-main-격리-시연)

각 행은 해당 커밋과 환경의 실행 기록입니다. 합성 데이터 검증의 범위는 로컬·CI 입력과 시나리오입니다.

## 로컬 실행

1. 선택한 체크아웃 루트에서 Windows PowerShell, Python 3.11 가상환경, Docker Compose를 준비합니다. [기존 설치 안내](https://github.com/psy0635-ctrl/catalogguard-lite/blob/049f976b43c6eae6b5d3d84936acdf83760fc440/README.md#12-설치-방법)
2. [시연 전 준비](docs/demo_runbook.md#2-시연-전-준비)에서 기존 설정을 보존하고 전용 프로젝트·환경 파일·루프백 포트를 지정합니다.
3. [계정 준비와 로그인 확인](docs/demo_runbook.md#계정-준비와-로그인-확인)에서 Alembic current/heads, 로컬 `/ready`, operator 로그인을 확인합니다.
4. [Reject 확인용](tests/fixtures/e2e/etl_browser_vendor.csv)과 [상품 반영용](tests/fixtures/e2e/etl_browser_promotion_vendor.csv) 합성 CSV로 배치를 준비한 뒤 [3분 Quick Demo](docs/demo_runbook.md#a-3-minute-quick-demo)를 시작합니다.

[비동기 시연](docs/demo_runbook.md#e-optional-비동기-웹-csv-etl)은 별도로 기능을 활성화합니다. 종료 시 시작에 사용한 Compose 프로젝트와 환경 파일을 그대로 사용합니다.

## 상세 문서

- [기술 설계와 구현 사례](docs/portfolio_project.md)
- [ETL 설계와 데이터 계약](docs/etl_mvp.md)
- [MVP 검증 기록과 환경별 범위](docs/mvp_validation.md)
- [PostgreSQL 쿼리·인덱스 분석](docs/sql_performance_analysis.md)
- [시연 런북](docs/demo_runbook.md)
- [기존 README 전문 · 기준 SHA 고정](https://github.com/psy0635-ctrl/catalogguard-lite/blob/049f976b43c6eae6b5d3d84936acdf83760fc440/README.md)

## 현재 상태와 한계

- **공식 Release** — [v0.3.0](https://github.com/psy0635-ctrl/catalogguard-lite/releases/tag/v0.3.0). 규칙 검수, ETL 저장, 승인 기반 반영·롤백은 해당 태그 소스에서 확인할 수 있습니다.
- **main의 미출시 기능** — 웹 비동기 CSV ETL과 PR #161 검수 화면·CSV 흐름 개선은 `v0.3.0` 이후 변경입니다.
- **검증 범위** — 동일 입력의 배치 재사용을 합성 데이터로 확인했습니다. 운영 규모의 처리량, broker 재전달과 장애 복구 보장은 미검증입니다.
- **운영 배포** — 현재 Railway 서비스, 배포 SHA, 운영 DB 마이그레이션 상태는 미확인입니다.
