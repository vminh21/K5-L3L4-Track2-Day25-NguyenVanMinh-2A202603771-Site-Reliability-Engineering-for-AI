# Báo cáo Day 25: SRE cho dịch vụ LLM

Họ tên: Nguyễn Văn Minh · MSSV: 2A202603771.

Máy đo: Apple M3 Pro, 11 lõi vật lý/logic, arm64, macOS 26.7.3; lượt `lab.py all` cuối chạy bằng Python 3.15.2 (xem `meta.python`). SLO giữ nguyên: TTFT p95 ≤ 800 ms, availability ≥ 0.99 trong 30 ngày. Mọi số đo dưới đây dẫn tới file do harness sinh; công thức và ước tính được ghi riêng.

## Phần A: SLI, SLO và baseline

**A1.** Chọn availability SLI = `N(status=200)/N(tất cả)`, mục tiêu ≥99%; latency SLI = `N(status=200 và TTFT≤800 ms)/N(status=200)`, mục tiêu ≥95%, đồng thời báo p95 theo quy ước harness. `good_rate` dùng cùng tử số latency nhưng chia tất cả request, nên phản ánh cả lỗi/từ chối và latency. TTFT tính đến token đầu, gồm queue/retry/backoff; TPOT đo tốc độ sinh tiếp theo. Token đầu nhanh vẫn có thể decode chậm, vì vậy không gộp chúng thành một latency. Baseline có cả hai SLI bằng 137/137; burn availability dùng budget 1%, không dùng nhầm 5% của mục tiêu latency. SLO là mục tiêu; lab không thiết lập điều khoản bồi thường SLA.

**A2.** [Baseline cuối](../results/baseline.json) có 137 request, 137 thành công, success/good rate = 1.0000/1.0000; TTFT p50/p95/p99 = 129.9/222.2/311.0 ms. TPOT p50/p95 = 9.68/9.95 ms. Đối chiếu [request JSONL](../results/baseline.requests.jsonl): lọc status 200, sort TTFT, lấy chỉ số zero-based `min(n−1, int(0.95*n))` = 130, thu được **222.2 ms**, khớp summary. Cách này không nội suy. [Span JSONL](../results/baseline.spans.jsonl) dùng GenAI semconv v0.1.0 của lab, nối log qua correlation/trace ID. Baseline là thử tải 15 giây, chưa chứng minh SLO của 30 ngày thực tế.

Đoạn mã sau tái tính p95 từ log đã lưu, chạy tại thư mục gốc và không phát lại tải:

```python
import json
from pathlib import Path
rows = [json.loads(x) for x in Path("results/baseline.requests.jsonl").read_text().splitlines()]
xs = sorted(r["ttft_ms"] for r in rows if r["status"] == 200)
p95 = xs[min(len(xs)-1, int(.95*len(xs)))]
assert p95 == json.loads(Path("results/baseline.json").read_text())["ttft_ms"]["p95"]
print(len(rows), len(xs), p95)
```

**A3.** Theo phép tính từ SLO: 30 × 24 × 60 = 43,200 phút; budget = 1% × 43,200 = **432 phút**. Với giả định tải đều 300 request/phút: tổng 12,960,000 request; budget = **129,600 request lỗi**. Đây là quy đổi theo giả định tải đều; budget theo request trong replay ngày/đêm cần tính theo lưu lượng thực tế.

## Phần B: Resilience dưới chaos

**B1.** Mỗi ô là `success_rate / p95 TTFT ms / amplification`; dấu — nghĩa là không có request thành công. Các lượt retry → breaker → fallback chạy tuần tự, mỗi lượt có thư mục và SHA policy riêng. Starter ban đầu được giữ nguyên; hàng starter Python 3.12 giúp so với các lượt mới cùng interpreter.

| Thay đổi và nguồn | errors | outage | ratelimit |
|---|---|---|---|
| [Starter lưu ban đầu (Python 3.15)](../results/before/chaos.json) | 0.7681 / 158.6 / 1.000 | 0.0000 / — / 1.000 | 0.8519 / 279.5 / 1.000 |
| [Starter kiểm lại (Python 3.12)](../results/checkpoints/cp2/chaos.json) | 0.7681 / 157.5 / 1.000 | 0.0000 / — / 1.000 | 0.8519 / 281.0 / 1.000 |
| [Retry tức thời; 2 attempts, timeout 1 s](../results/experiments/maxscore-retry-immediate/chaos.json) | 0.9275 / 233.1 / 1.217 | 0.0000 / — / 2.000 | 0.8519 / 226.4 / 1.148 |
| [Thêm full jitter và tôn trọng retry-after](../results/experiments/cp2-01-retry/chaos.json) | 0.9420 / 207.6 / 1.232 | 0.0000 / — / 2.000 | 0.8889 / 1121.9 / 1.173 |
| [Thêm breaker: 4 lỗi, reset 2 s](../results/experiments/cp2-02-breaker/chaos.json) | 0.9420 / 204.3 / 1.232 | 0.0000 / — / 0.174 | 0.7778 / 283.1 / 0.889 |
| [Thêm fallback-small](../results/experiments/cp2-03-fallback/chaos.json) | 1.0000 / 173.1 / 1.290 | 1.0000 / 97.0 / 1.174 | 0.8765 / 1143.4 / 1.247 |
| [Cuối cùng, có cả admission control](../results/chaos.json) | 1.0000 / 170.1 / 1.290 | 1.0000 / 92.6 / 1.174 | 0.8642 / 1157.1 / 1.173 |

Retry đơn lẻ tăng số cuộc gọi lúc outage từ 1 lên 2/request mà không cứu success. Breaker giảm amplification xuống 0.174; fallback sau đó phục hồi outage lên 100% với amplification 1.174. Bản cuối đạt các ngưỡng đo B của rubric ở lượt này. `fallback_share` cuối: errors = 0.0725, outage = 1.0. Mock không đo chất lượng câu trả lời nên không suy ra fallback có chất lượng tương đương model chính.

**B2.** Retry 429, 500, 502, 503, 504 vì có khả năng tạm thời; không retry 400/401/403/404/422 hay 501/505 vì cần sửa request, quyền hoặc cấu hình. Đây là inference mock không có tác dụng phụ; production có side effect cần idempotency key và xác định request đã thực thi hay chưa. Hai attempts/model giới hạn tải; full jitter chọn đều trong `[0, min(0.2, 0.05*2^(attempt−1))]` giây. Timeout socket 1 giây thay cho 10 giây, không phải deadline toàn request. Breaker mở sau 4 lỗi liên tiếp, chờ 2 giây rồi cho một request probe; lock và chủ sở hữu probe ngăn nhiều thread cùng thử. Kết quả cũ đang bay không tự đóng breaker đang open.

**B3.** [Starter 3.12](../results/checkpoints/cp2/chaos.json) ở ratelimit có success 0.8519 và p95 281.0 ms; [retry](../results/experiments/cp2-01-retry/chaos.json) tăng success lên 0.8889 nhưng p95 thành 1121.9 ms. Bản cuối có success 0.8642, good rate 0.8025, p95 1157.1 ms. Chọn tôn trọng `retry-after` như mức chờ tối thiểu, cộng jitter, và chỉ retry một lần/model; không cắt header xuống dưới 800 ms để làm đẹp TTFT. Đánh đổi là ratelimit chưa đồng thời đạt cả latency và availability SLO. Fallback không tạo quota mới vì provider dùng cùng bucket theo API key cho hai model.

Giới hạn hook: `record(success)` không nhận status/key nên breaker có thể mở vì 429 của một key và ảnh hưởng model chung; `allow()` được gateway gọi một lần trước vòng retry nên một request probe có thể chứa hai attempts. Production nên phân biệt quota theo key với sức khỏe model, có deadline tổng và chính sách fallback theo loại lỗi. Với header lớn hơn 30 giây, clamp sleep trong gateway frozen cũng cần được xử lý lại ở production.

## Phần C: Công bằng giữa tenant và load shedding

**C1.** Cấu hình cuối: rate 10 request/s/tenant, burst 12, in-flight 10. Từ 6 slot và W≈0.4197 s ở D2, capacity ước lượng 14.30/s; rate 10 chiếm khoảng 70.0% capacity, đủ dư so với shop 8/s và chặn noisy 30/s. Tổng quota ba tenant vẫn có thể vượt capacity nên cần cap chung. Với TTFT nền 0.12 s và SLO 0.8 s, queue chỉ có khoảng 0.68 s; chọn 4 request chờ cho độ chờ trung bình thô `4*0.4197/6≈0.280 s`, cộng TTFT nền còn dưới ngưỡng, dành phần còn lại cho jitter/burst. Đây là thiết kế sơ bộ, được kiểm lại bằng p95 fair/ramp, không phải bảo đảm hàng đợi chặt.

Burst 8 từng làm rơi 3/137 request baseline, success 0.9781 ([bằng chứng](../results/experiments/cp3-03-burst8-baseline/baseline.json)); burst 12 khôi phục baseline mà không tăng rate dài hạn. Token credit không đồng nghĩa cấp slot: cap 10 vẫn giới hạn công việc. [Thử cap 12](../results/experiments/cp3-05-inflight12-validation/fairness.json) không tăng shop.good_rate và làm p95 xấu hơn [cap 10](../results/experiments/cp3-04-burst12-validation/fairness.json), nên giữ 10. Cap là mềm vì gateway đọc/tăng in-flight riêng; burst lớn hơn không bảo đảm fairness tuyệt đối.

**C2.** Mỗi ô là `good_rate / p95 TTFT ms`. Các hàng trung gian và bản cuối đều có nguồn:

| Thay đổi | shop | noisy |
|---|---|---|
| [Starter](../results/checkpoints/cp3/fairness.json) | 0.1111 / 9966.4 | 0.0459 / 9967.2 |
| [Bucket 10/s, burst 8; chưa shed](../results/experiments/cp3-01-bucket/fairness.json) | 1.0000 / 689.0 | 0.3508 / 691.3 |
| [Bucket + shed in-flight 10](../results/experiments/cp3-02-shedding/fairness.json) | 1.0000 / 308.6 | 0.3311 / 281.1 |
| [Cuối: burst 12, in-flight 10](../results/fairness.json) | 0.9444 / 381.1 | 0.3377 / 335.9 |

Bản cuối shop có 36 request, status counts `{'200': 34, '503': 2}`; noisy có 305 request, `{'200': 103, '503': 8, '429': 194}` ([fairness](../results/fairness.json)). Request bị bucket từ chối có reason `tenant_rate_limit` (429); shedding có reason `shed` (503). Từ chối sớm trả lại tài nguyên thay vì giữ queue đến gần timeout như starter; lợi ích phải đọc cùng goodput và tỷ lệ thành công của tenant. Shedding vẫn tính là lỗi availability: không thể tuyên bố mọi request đạt SLO khi quá tải. Chỉ dùng in-flight để tránh p95 của các thành công đã hoàn tất bị cũ và giữ hệ thống đóng mãi.

**C3.** Với 3 replica giữ bucket riêng, rate 10 thành tổng 30 request/s và burst 12 thành 36 nếu client trải đều; quota mong muốn đã bị nhân ba. Production dùng một khóa quota/tenant dùng chung, Redis Lua để refill→check→debit nguyên tử; thao tác rời rạc có thể cùng đọc đủ token rồi chi vượt. Cần TTL, thời gian nhất quán và chính sách khi Redis lỗi. Với LLM phải reserve token input + output dự kiến, đối soát usage và hoàn phần thừa; giới hạn theo tenant/key/model thay vì coi mọi request có cùng chi phí. Bucket + cap chung chưa phải bộ lập lịch bảo đảm fairness cho mọi tải.

## Phần D: Capacity, đầu gối, Little's law

**D1.** [Starter ramp](../results/checkpoints/cp4/ramp.csv) và [ramp cuối](../results/ramp.csv):

Tải là open-loop Poisson: lịch đến độc lập thời gian phản hồi, nên server chậm không tự làm giảm tải như closed-loop và che mất đầu gối (coordinated omission). Offered là tốc độ danh nghĩa; số request thực tế từng bậc khác do ngẫu nhiên, cần xem cả cột requests của CSV.

| Offered RPS | Goodput trước | Goodput sau | p95 sau (ms) | Good rate sau |
|---:|---:|---:|---:|---:|
| 4 | 3.5 | 3.5 | 157.3 | 1.0 |
| 8 | 6.33 | 6.33 | 232.9 | 1.0 |
| 12 | 11.83 | 11.33 | 415.5 | 0.9577 |
| 16 | 6.5 | 14.83 | 437.9 | 0.8476 |
| 20 | 4.67 | 14.67 | 439.7 | 0.7586 |
| 24 | 5.17 | 14.5 | 479.5 | 0.6 |
| 28 | 3.0 | 14.67 | 489.9 | 0.4972 |

[Meta trước](../results/checkpoints/cp4/ramp_meta.json) đánh dấu bậc đầu dưới SLO là 16 RPS; [meta sau](../results/ramp_meta.json) là 12 RPS. Harness định nghĩa mốc này bằng `good_rate < 0.99`, nên từ chối chủ động có thể làm mốc xuất hiện sớm hơn; không được gọi đó là capacity tổng đã giảm mà bỏ qua goodput. Ở 28 RPS, goodput sau = 14.67, bằng 98.92% max 14.83, đạt yêu cầu ≥80%. Latency của request thành công được bảo vệ trong khi các request dư bị từ chối; availability tổng ở tải đó chưa đạt 99%.

**D2.** Little dùng trung bình và cùng ranh giới hệ thống: `L=λW`. Main-large có 6 slot; 32 output token giữ slot lý tưởng `W=0.12+31*0.008=0.368 s`, nên `λ_max≈6/0.368=16.30 req/s` ([provider](../vlab/provider.py)). Max goodput sau 14.83/s bằng 91.0% trần này; thay vào Little cho `L_slots≈14.83*0.368=5.46<6`, nhất quán về công suất. Bậc starter offered 16 thực tế có 105/6=17.50 request/s; yêu cầu slot lý tưởng 6.44>6 giải thích queue tăng ở đầu gối. Dùng TTFT 0.12 s thay W sẽ dự đoán sai tới 50 req/s vì bỏ toàn bộ decode.

Kiểm bằng thời gian quan sát [baseline JSONL](../results/baseline.requests.jsonl): TPOT trung bình 9.668 ms cho W_service≈0.4197 s và capacity≈14.30/s; W_gateway trung bình 0.4372 s với λ=137/15 cho L_gateway≈3.99. W_gateway gồm queue/HTTP nên không đồng nhất W_slot. Các ước tính khác nhau vì overhead sleep thay đổi theo tải, jitter và ramp chỉ phát 6 giây/bậc rồi drain; goodput chia thời gian phát, không phải toàn bộ thời gian drain. Đây là kiểm nhất quán capacity, chưa phải đo occupancy độc lập trong steady state. Không cộng slot fallback vào capacity primary khỏe.

**D3.** Không lấy max goodput làm capacity đạt SLO: ở tải cao có nhiều request bị từ chối. Bậc offered cao nhất của ramp cuối còn `good_rate ≥ 0.99`, success ≥0.99 và p95 ≤800 ms là **8 RPS**. Với 20% dự phòng, tải quy hoạch mỗi cặp gateway/provider là `0.8*8 = 6.4 RPS`; cần `ceil(60 / 6.4) = 10` cặp hoạt động, đề xuất **11 gateway + 11 provider replica** để chịu một cặp hỏng. Đây là ước tính bảo thủ từ bench một cặp, chưa phải kết quả load test 60 RPS hoặc số replica tối thiểu. Giả định workload/output length tương tự, tải cân bằng đều, replica có tài nguyên độc lập, quota đồng bộ đúng và không có bottleneck khác; cần đo dài hơn để giảm độ bảo thủ. Thêm gateway đơn lẻ không thêm slot provider.

Lý do đếm gateway/provider theo cặp: gateway hiện chỉ gọi một endpoint provider được cấu hình khi khởi động. Nhân cặp giữ nguyên topology đã thử; muốn scale hai lớp độc lập phải bổ sung cân bằng tải provider và đo lại. N+1 vẫn cần được diễn tập, không suy ra fault tolerance thực tế từ phép chia capacity.

Quota cũng phải đổi theo capacity: nếu vẫn chỉ có 3 tenant thì rate 10/s/tenant toàn cục chỉ nhận 30/s; muốn nhận 60/s chia đều cần cấp ít nhất 20/s/tenant. Prompt harness khoảng 72 input token; 60 RPS cần khoảng 259,200 input token/phút, hay 86,400/key/phút với 3 key, vượt 60,000/key của mock. Cần thỏa thuận quota/provider/key routing phù hợp trước khi coi kế hoạch replica là khả thi; không giả định scale ngang tự nhân quota của một provider bên ngoài.

## Phần E: Cảnh báo, runbook, postmortem

**E1.** [Ba rule](alerts.json) dùng AND giữa burn cửa sổ dài/ngắn, so sánh `>`: page-fast 60/5 phút với burn 14.4; page-slow 360/30 phút với burn 6; ticket-chronic 4320/360 phút với burn 1. `burn = (Σerror/Σrequest)/0.01`. Với giả định tải đều, phần budget tiêu là `burn * thời_gian / 43,200`: 14.4×60/43,200 = **2%**, 6×360/43,200 = **5%**, 1×4320/43,200 = **10%**. Cửa sổ dài lọc spike; cửa sổ ngắn giúp rule tắt khi sự cố hết. Severity ticket dành cho suy giảm kéo dài chưa cần đánh thức on-call.

[Replay cuối](../results/alerts.json) có kết quả dưới đây; độ trễ tính bằng phút, — là không phát cảnh báo. `budget_consumed` đã trừ lỗi nền và chuẩn hóa theo tổng request 30 ngày; số thực tế khác công thức tải đều vì lưu lượng ngày/đêm.

| Sự cố | Page delay | Ticket delay | Budget thực tế |
|---|---:|---:|---:|
| `fast_burn` | 34 | — | 4.66% |
| `slow_burn` | 273 | — | 2.40% |
| `blip` | — | — | 0.29% |
| `chronic` | — | 2200 | 19.13% |

Fast/slow được page; chronic chỉ ticket; blip không page; `noise_pages = 0`, thay cho 5 của [starter](../results/before/alerts.json). Các điều kiện E đo lường đạt ở replay này.

**E2. Runbook page-fast.** Chủ trì: SRE trực; phối hợp nhóm ứng dụng và người phụ trách provider.

1. Xác nhận cả cửa sổ 60 và 5 phút vượt burn 14.4; xem request volume, error ratio và budget còn lại, tránh đọc tỷ lệ trên mẫu quá nhỏ.
2. Phân nhóm log theo `tenant`, `status`, `reason`, `model`; nối `correlation_id` với span. Xem `attempts`, `fallback`, TTFT/TPOT/total, usage token; đối chiếu `provider_calls`, amplification, goodput trong summary tương ứng. Replay burn chỉ có lịch sử availability, không sinh log/span request; log chaos là bằng chứng cho cơ chế gateway, không phải log của fast_burn.
3. Phân loại: 503/504 và breaker có thể là lỗi provider; 429 `tenant_rate_limit` là chặn gateway; 429 từ provider liên quan ITPM; `shed` phản ánh thiếu admission capacity. `/healthz` chỉ liveness, `/readyz` trong lab chỉ trạng thái drain, không chứng minh provider khỏe.
4. Nếu model chính lỗi, xác nhận fallback hoạt động rồi chuyển tải có kiểm soát; theo dõi fallback share và chất lượng. Giữ attempts hữu hạn, tránh tăng retry khi amplification đang tăng. Lab nạp policy khi khởi động nên đổi CONFIG cần restart; không có hot reload.
5. Nếu tenant ồn, siết quota đã đo kiểm và duy trì cap in-flight để giữ goodput. Nếu là quota provider, tôn trọng retry-after, giảm tải hoặc dùng quota/provider độc lập hợp lệ; chuyển model chung key không bảo đảm thêm quota.
6. Sau mỗi thay đổi, đo lại success, good rate, p95, amplification và phân bố ảnh hưởng tenant. Rollback thay đổi nếu làm các tenant bình thường xấu hơn.
7. Escalate tới provider/platform nếu fallback vẫn lỗi hoặc page tiếp tục sau một cửa sổ ngắn 5 phút sau giảm thiểu; kèm timeline, trạng thái key/quota đã che thông tin nhạy cảm, correlation ID và tốc độ tiêu budget.
8. Đóng khi page đã clear, cửa sổ ngắn hồi phục và success/TTFT/goodput ổn định; xác nhận xu hướng burn dài giảm. Nới quota/fallback từng bước, theo dõi tái phát, ghi timeline và mở action item. Ngưỡng escalate là quy trình đề xuất, chưa được replay kiểm nghiệm như một thao tác tự động.

Lệnh phân loại log gateway đã lưu (chạy từ gốc repo; không phải dữ liệu live của replay):

```python
import json
from pathlib import Path
from collections import Counter
rows = [json.loads(x) for f in Path("results").glob("chaos-*.requests.jsonl")
        for x in f.read_text().splitlines()]
print(Counter((r["tenant"], r["status"], r["reason"], r["model"]) for r in rows))
```

Khi diễn tập HTTP thủ công, chạy `PYTHON=python3.12 make serve` ở terminal riêng rồi kiểm `curl -s localhost:8025/healthz` và `curl -s localhost:8025/readyz`. Lab không có endpoint thay CONFIG trực tiếp; muốn thay policy phải dừng/khởi động lại, giữ bằng chứng trước/sau bằng `lab.py --out`.

**E3. Postmortem fast_burn — tình huống mô phỏng, không đổ lỗi.**

- **Tóm tắt/tác động:** replay có error ratio 25% trong 60 phút; tiêu 4.66% budget availability 30 ngày sau khi trừ nền. Không suy ra số khách hàng hay doanh thu vì mô phỏng không cung cấp dữ liệu đó.
- **Timeline mô phỏng:** m=7800 bắt đầu; m=7834 page đầu tiên (trễ 34 phút); m=7860 hết cửa sổ sự cố. Replay không mô phỏng thao tác on-call nên không gán công lao phục hồi cho fallback hoặc một người cụ thể.
- **Nguyên nhân:** trong mô phỏng, `synth_timeline` áp error ratio 0.25 theo `INCIDENTS`; burn không gọi gateway, nên không quy lỗi cho policy từ replay này. Giả thuyết production là upstream provider suy giảm; cần đối chiếu 503/504 theo model, attempts và quota để phân biệt với quá tải, chưa có dữ kiện xác nhận giả thuyết.
- **Điều làm tốt:** bắt được sự cố, không page vì blip/spike. **Cần cải thiện:** độ trễ phát hiện 34 phút; replay thiếu trace để chẩn đoán nguyên nhân và hook chưa phân biệt lỗi model với throttling theo key.
- **Hành động đề xuất:** SRE, hạn 2 ngày sau diễn tập: kiểm replay phát hiện/clear trên nhiều tải, nghiệm thu đủ các cờ summary và zero noise; Platform, hạn 7 ngày: thêm deadline và phân loại breaker theo key/status, nghiệm thu 429 một key không ngắt key khác; nhóm ứng dụng, hạn 14 ngày: kiểm chất lượng fallback và diễn tập rollback, có biên bản chấp nhận. Owner là vai trò và hạn đề xuất, chưa phải việc đã triển khai.

### Kiểm chứng cuối

Trong lượt kiểm lặp trước đó, policy/SLO/alert được chép vào snapshot Git sạch, giữ nguyên file frozen và chạy A–E: [baseline](../results/experiments/maxscore-clean-replay/baseline.json) success 1.0000, p95 232.8 ms; [chaos](../results/experiments/maxscore-clean-replay/chaos.json) errors/outage success đều 1.0; [shop.good_rate](../results/experiments/maxscore-clean-replay/fairness.json) 0.9444; [goodput 28 RPS](../results/experiments/maxscore-clean-replay/ramp.csv) 15.17, bằng 100.00% max; [alert replay](../results/experiments/maxscore-clean-replay/alerts.json) giữ đủ điều kiện, không page nhiễu. Các ngưỡng đo lường đạt ở cả lượt kiểm lặp và bộ kết quả cuối trong `results/`; kiểm tra hình thức bằng `labkit` cũng đạt.

## Ghi chú dùng AI

Tôi sử dụng OpenAI Codex để đọc đề và mã nguồn, triển khai retry/backoff, circuit breaker, fallback, token bucket và load shedding; cấu hình các luật cảnh báo; soạn thảo và rà soát báo cáo. Codex cũng hỗ trợ chạy harness, đối chiếu log, kiểm tra SHA của policy/alert và các file frozen, kiểm tra truy cập đồng thời của hook và HTTP integration. AI tham gia trực tiếp vào cả mã nguồn và nội dung báo cáo.

Claude Code (Anthropic) được sử dụng để chạy lượt `lab.py all` cuối bằng Python 3.15.2 và cập nhật số liệu trong A2, B1/B3, C1/C2, D1/D2 theo bộ `results/` mới, giữ nguyên lập luận. Các lần chỉnh văn phong sau đó không thay đổi policy, alert hoặc chạy lại tải.

Tôi đã đọc lại và rà soát báo cáo trước khi nộp. Các số đo được dẫn tới kết quả gốc; p95 và các phép tính budget/capacity được đối chiếu từ log và cấu hình của lab. Tôi chịu trách nhiệm về nội dung bài nộp và việc khai báo phạm vi sử dụng AI nêu trên.
