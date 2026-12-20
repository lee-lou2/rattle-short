<p align="center">
  <img src="assets/hero.jpg" alt="rattle-short" width="100%" />
</p>

<h1 align="center">rattle-short</h1>

<p align="center">
  <strong>운영 중인 Rust/PostgreSQL URL 단축기를 <a href="https://github.com/anthropics/rattle">Anthropic Rattle</a>로 재구현해 AnTT로 x86-64 기계어 바이트까지 형식 검증한 실전 웹 서비스 — 637 KiB 정적 바이너리, Rust Axum 대비 2.0×–2.6× 고속화.</strong>
</p>

<p align="center">
  <a href="docs/VERIFICATION_AUDIT.md"><img src="https://img.shields.io/badge/AnTT%20theorems-358%20proved-16a34a?style=flat" alt="358 AnTT theorems proved" /></a>
  <a href="docs/VERIFICATION_AUDIT.md"><img src="https://img.shields.io/badge/axioms%20%2F%20FFI-0%20%2F%200-16a34a?style=flat" alt="0 axioms / 0 FFI" /></a>
  <img src="https://img.shields.io/badge/binary-637%20KiB%20static%20ELF-4a5deb?style=flat" alt="637 KiB static ELF" />
  <img src="https://img.shields.io/badge/8c%20hot__302-628k%20RPS%20(2.25%C3%97)-4a5deb?style=flat" alt="628k RPS" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue?style=flat" alt="MIT License" /></a>
  <a href="https://u.lou2.kr"><img src="https://img.shields.io/badge/live-u.lou2.kr-4a5deb?style=flat" alt="Live u.lou2.kr" /></a>
</p>

<p align="center">
  <a href="README.md">English</a> · 한국어
</p>

<div align="center">
  <img src="assets/demo.gif" alt="rattle-short 실측 벤치마크 런칭 프리뷰" width="88%" />
</div>

> **실험적 쇼케이스 — 독립 보안 감사 미실시.** Rattle은 알려진 검증 공백이 있는 비유지 리서치 프리뷰입니다([정직한 한계](#정직한-한계와-rattle-트레이드오프)). 이 저장소는 운영 중인 Rust 단축기([`lee-lou2/url-shortener`](https://github.com/lee-lou2/url-shortener), [`u.lou2.kr`](https://u.lou2.kr))를 순수 Rattle로 포팅해 **axiom 0개 · FFI 0개 · glibc 0개 · E2E 18/18 패리티(차이 0건)**로 검증하고 Axum과 정면 벤치마크한 결과물입니다.

## 핵심 실측 결과 (AMD EPYC 7B13 · 24 vCPU · PostgreSQL 16.16)

- **Rust (`Axum 0.8 + SQLx + moka + mimalloc`) 대비 전 비-WAL 워크로드 2.00×–2.62× 고속화:**
  - **1코어 `hot_302`:** `46,943` → **`93,690 RPS`** (**`2.00×`**) · p99 `1.63 ms → 0.78 ms`
  - **8코어 `hot_302`:** `279,644` → **`628,366 RPS`** (**`2.25×`**) · p50 `225 µs → 92 µs` · p99 `428 µs → 252 µs`
  - **8코어 `invalid_404` (PG 스캔 0건):** `282,419` → **`639,421 RPS`** (**`2.26×`**)
  - **1코어 `hot_302` (16× 파이프라이닝):** **단일 코어 `1,043,617 RPS`** (`0.96 ms` p50)
  - **4코어 `create_dup` (SHA-256 + PG 중복 제거, 시퀀스 소모 0):** `39,614` → **`98,654 RPS`** (**`2.49×`**)
- **바이너리 14.5× 소형화 · 메모리 4.5×–14.1× 절감:**
  - **바이너리:** `9.06 MiB` 동적 glibc (Rust) → **`637.0 KiB` 정적 zero-glibc ELF** (Rattle)
  - **유휴 RSS:** `16.02 MiB` → **`1.14 MiB`** (**`14.1×` 절감**) · **8코어 639k RPS 피크 RSS:** `37.26 MiB` → **`8.36 MiB`** (**`4.5×` 절감**)
- **형식 증명 포함 증분 릴리즈 빌드 21.9× 고속화:** `47.98초` (`cargo build --release` LTO) → **`2.19초`** (`bazel build //:url_shortener` 검증 O3)
- **증명 과정에서 실제 버그 2건 포착:**
  1. **운영 Rust 코드의 실제 버그 발견:** `encode_short_key` / `parse_short_key` 전단사 증명(`ShortKey.antt`) 중, 기존 Rust 구현의 `encode_short_key(3844, "AZ")`가 5자리 `"A100Z"`를 출력하고 파서가 이를 V1으로 오분류해 거부(`3906`은 잘못된 ID로 디코딩)하는 결함을 발견했습니다. `rattle-short`는 `Legacy` `id ≤ 3843`을 강제해 전단사를 기계 증명했습니다.
  2. **캐시 축출 `u64::MAX` 오버플로 포착:** `crates/cache/src/shard.rt` 증명 의무가 `total_bytes + incoming > max_bytes`의 오버플로 경계를 잡아내 `total_bytes > max_bytes - incoming`으로 수정했습니다.

## 아키텍처

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/architecture-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/diagrams/architecture-light.png">
  <img alt="rattle-short 전체 아키텍처 및 형식 검증 파이프라인" src="docs/diagrams/architecture-light.png" width="100%">
</picture>

- **컴파일 타임:** 7개 라이브러리 크레이트 + `src/main.rt` + `specs/*.antt` + `proofs/*.antt` (`#[total]` 함수 391개 · AnTT 정리 358개 · axiom 0개 · FFI 0개)를 **AnTT**로 검증하고 **Rattle 자체 호스팅 O3 백엔드**(`o3 = True, whole_program = True`, LLVM 아님)가 `637 KiB` 단일 정적 x86-64 Linux ELF로 컴파일합니다.
- **런타임:** 코어별 `SO_REUSEPORT` + `epoll` 워커가 전용 커넥션 슬랩과 락 없는 1,024슬롯 L0 `WorkerCache`를 소유하고, 128개 캐시라인 정렬(`#[repr(align(128))]`) L1 샤드가 프리베이크 HTTP/1.1 와이어 바이트를 보관합니다. 캐시 히트는 **힙 할당 0회 · 단일 `send_message(MSG_NOSIGNAL)`** 시스템콜(프리베이크 와이어 + 1초 `Date:` 헤더)로 완료됩니다.
- **영속성:** 캐시 미스·`POST /v1/urls`·`GET /ready`는 제한된 동기 DB 워커 풀로 오프로드되며, 순수 Rattle `pg_wire`는 파라미터화 `Bind`만 사용해 통신합니다(SQLi 불가, 중복 생성 시 시퀀스 소모 0).

## 핫패스 비교: Rust (`Axum 0.8`) vs. Rattle (직접 `epoll`)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/hot-path-flow-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/diagrams/hot-path-flow-light.png">
  <img alt="Rust Axum 0.8 대비 Rattle 직접 epoll 핫패스 비교" src="docs/diagrams/hot-path-flow-light.png" width="100%">
</picture>

## 벤치마크 (100% 실측 데이터)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/benchmarks-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/diagrams/benchmarks-light.png">
  <img alt="Rust Axum 0.8 vs Rattle 검증 O3 실측 벤치마크 차트" src="docs/diagrams/benchmarks-light.png" width="100%">
</picture>

전체 리포트: [`bench/REPORT.md`](bench/REPORT.md) · 원본 JSON: [`bench/results.json`](bench/results.json).
환경: AMD EPYC 7B13 (`avx2, bmi2, popcnt, aes, sha_ni`), 24 vCPU, 47 GiB RAM, Linux `6.6.159+`, PostgreSQL `16.16`, `taskset` 코어 분리(서버 `0`/`0-3`/`0-7`, 로드젠 `8-15`, PG `16-23`), `c = 64`, 2초 워밍업 + 3×8초 중앙값(전 구간 오류 `0`건).

| 시나리오 | 코어 | Rust (`Axum 0.8 + moka`) | Rattle (`o3 + whole_program`) | 배율 | Rust p50 / p99 | Rattle p50 / p99 |
|---|---:|---:|---:|---:|---:|---:|
| `hot_302` (1× keep-alive) | 1 | 46,943 RPS | **93,690 RPS** | **2.00×** | 1.38 / 1.63 ms | **0.68 / 0.78 ms** |
| `hot_html` (5.8 KiB HTML+CSP) | 1 | 43,279 RPS | **87,964 RPS** | **2.03×** | 1.51 / 1.75 ms | **0.73 / 0.87 ms** |
| `invalid_404` (PG 쿼리 0) | 1 | 46,249 RPS | **102,299 RPS** | **2.21×** | 1.41 / 1.58 ms | **0.62 / 1.10 ms** |
| `cold_miss` (20만 행 PG16) | 1 | 36,550 RPS | **54,604 RPS** | **1.49×** | 1.80 / 2.32 ms | **0.98 / 3.81 ms** |
| `create_dup` (`POST` 중복) | 1 | 12,862 RPS | **33,676 RPS** | **2.62×** | 5.02 / 5.84 ms | **1.74 / 3.68 ms** |
| `create_new` (`POST` 신규) | 1 | 6,448 RPS | **10,270 RPS** | **1.59×** | 9.79 / 13.37 ms | **6.14 / 7.47 ms** |
| `hot_302` (16× 파이프라인)\* | 1 | 24,945 RPS | **1,043,617 RPS** | **41.84×**\* | 40.90 / 42.00 ms | **0.96 / 1.90 ms** |
| `hot_302` (1× keep-alive) | 4 | 155,855 RPS | **344,773 RPS** | **2.21×** | 0.41 / 0.74 ms | **0.17 / 0.45 ms** |
| `hot_html` (5.8 KiB HTML+CSP) | 4 | 138,391 RPS | **306,041 RPS** | **2.21×** | 0.46 / 0.83 ms | **0.21 / 0.47 ms** |
| `invalid_404` (PG 쿼리 0) | 4 | 153,546 RPS | **344,078 RPS** | **2.24×** | 0.42 / 0.74 ms | **0.18 / 0.44 ms** |
| `cold_miss` (20만 행 PG16) | 4 | 109,688 RPS | **211,897 RPS** | **1.93×** | 0.58 / 0.87 ms | **0.21 / 2.79 ms** |
| `create_dup` (`POST` 중복) | 4 | 39,614 RPS | **98,654 RPS** | **2.49×** | 1.61 / 2.02 ms | **0.40 / 5.01 ms** |
| `create_new` (`POST` 신규) | 4 | 10,156 RPS | **10,643 RPS** | **1.05×** | 6.17 / 8.61 ms | **5.95 / 6.93 ms** |
| `hot_302` (1× keep-alive) | 8 | 279,644 RPS | **628,366 RPS** | **2.25×** | 0.23 / 0.43 ms | **0.092 / 0.252 ms** |
| `hot_html` (5.8 KiB HTML+CSP) | 8 | 262,262 RPS | **551,695 RPS** | **2.10×** | 0.24 / 0.46 ms | **0.105 / 0.268 ms** |
| `invalid_404` (PG 쿼리 0) | 8 | 282,419 RPS | **639,421 RPS** | **2.26×** | 0.22 / 0.42 ms | **0.092 / 0.221 ms** |
| `cold_miss` (20만 행 PG16) | 8 | 172,776 RPS | **296,153 RPS** | **1.71×** | 0.36 / 0.81 ms | **0.146 / 1.740 ms** |
| `create_dup` (`POST` 중복) | 8 | 52,424 RPS | **127,232 RPS** | **2.43×** | 1.19 / 2.14 ms | **0.336 / 2.886 ms** |
| `create_new` (`POST` 신규) | 8 | 10,257 RPS | **10,389 RPS** | **1.01×** | 6.13 / 8.17 ms | **6.131 / 7.100 ms** |

\* *파이프라이닝 주석: 16× 파이프라이닝에서는 Hyper/Axum이 응답을 개별 플러시해 루프백 TCP 40ms 지연 ACK가 걸린 반면(`40.9 ms`), `rattle-short`는 16개 응답을 한 번의 `sendto`로 병합 전송합니다(1코어 `1.04M RPS`). 일반 HTTP/1.1 keep-alive 비교는 `1×` 행(`2.00×–2.62×`)을 참고하세요.*

| 시스템 & 검증 지표 | Rust (`Axum 0.8 + moka`) | Rattle (`o3 + whole_program`) | 비교 |
|---|---:|---:|---:|
| 바이너리 크기 | 9.06 MiB (동적 glibc) | **637.0 KiB** (정적 zero-glibc) | **14.5× 소형화** |
| 유휴 RSS | 16.02 MiB | **1.14 MiB** | **14.1× 절감** |
| 피크 RSS (8코어 639k RPS) | 37.26 MiB | **8.36 MiB** | **4.5× 절감** |
| 콜드 스타트 (`/health` 200) | 19.04 ms | **19.12 ms** | 1.00× |
| 1줄 수정 증분 릴리즈 빌드 | 47.98초 (`lto="thin"`) | **2.19초** (형식 검증 포함) | **21.9× 고속화** |
| 검증 `#[total]` 함수 / AnTT 정리 | 0 / 0 | **391 / 358** | — |
| Axioms / FFI axioms / `proved = False` | 미검증 | **0 / 0 / 0** | — |
| 단위 테스트 / E2E 패리티 (PG16) | 17/17 E2E | **5/5 단위 · 18/18 E2E (차이 0)** | 100% 패리티 |

## 형식 검증 체인 & 정리 카탈로그

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/verification-chain-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/diagrams/verification-chain-light.png">
  <img alt="형식 검증 체인과 정직한 TCB 경계" src="docs/diagrams/verification-chain-light.png" width="100%">
</picture>

검증 판정 바이너리 SHA-256: `44dbc71e7e1d7e145c9752fe171c1c317791c9283ec9c49ffb8534b762bf2785` · 상세 감사: [`docs/VERIFICATION_AUDIT.md`](docs/VERIFICATION_AUDIT.md).

## 빠른 시작

```bash
# 1. Bazel 빌드 & 단위 테스트 (x86-64 Linux + ../rattle 툴체인)
bazel build //crates/... //:url_shortener
bazel test //crates/...

# 2. FROM scratch 컨테이너 실행
mkdir -p dist && cp bazel-bin/url_shortener dist/url-shortener-rattle && chmod 0555 dist/url-shortener-rattle
docker build --platform linux/amd64 -t rattle-short:local .
docker run --rm rattle-short:local --verify-summary
```

Kubernetes / Traefik v3.7 무중단 페일오버 구성은 [`deploy/k3s/ROLLOUT.md`](deploy/k3s/ROLLOUT.md) 및 [`deploy/k3s/url-shortener.yaml`](deploy/k3s/url-shortener.yaml)에 정리되어 있습니다.

## 정직한 한계와 Rattle 트레이드오프

1. **Rattle은 독립 보안 감사를 거치지 않은 리서치 프리뷰입니다.** 알려진 검증 공백이 있습니다.
2. **신뢰된 `.rt → MIR` 프론트엔드와 AnTT 커널:** 형식 의미론은 MIR 기준이며 부트스트랩된 `rattle` 컴파일러 자체는 미검증입니다.
3. **모델 vs 실 하드웨어/OS:** 증명은 `x86-model`과 Linux 프로세스 모델에서 끝납니다.
4. **미증명 속성:** 타이밍 부채널, OOM 중단 부재, 라이브니스, PostgreSQL 엔진 정확성, 엣지 TLS 보안.
5. **평문 PG v3 & `https://` 웹훅 (Zero-FFI 트레이드오프):** 0 FFI axioms 유지를 위해 `pg_wire`는 신뢰된 내부 네트워크 평문으로 동작하며, `https://` 웹훅은 외부 프록시 사이드카 없이 평문 다운그레이드 없이 거절합니다.
6. **타깃 제한:** **x86-64-v3 Linux 전용**(macOS·ARM64 백엔드 미지원).

## 문서 및 링크

[검증 감사 리포트](docs/VERIFICATION_AUDIT.md) · [벤치마크 리포트](bench/REPORT.md) · [Kubernetes 배포 가이드](deploy/k3s/ROLLOUT.md) · [형제 프로젝트 (`rattle-gate`)](https://github.com/lee-lou2/rattle-gate) · [원본 Rust 저장소](https://github.com/lee-lou2/url-shortener) · [라이브 서비스 (`u.lou2.kr`)](https://u.lou2.kr)

## 라이선스 및 출처

- **`rattle-short`:** [MIT License](LICENSE).
- **Rattle / AnTT / `x86-model`:** Copyright 2026 Anthropic PBC, Apache License 2.0 ([NOTICE](NOTICE) 참고).
