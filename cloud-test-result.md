унших: 401 · CPU 4 · RAM 15Gi · 120с видео 44.7с-д · /tmp сул 60G · YouTube хаалттай

# Үүлэн орчны хэмжилт (2026-12-18)

## 1. Өгөгдөл унших эрх

| Шалгалт | Үр дүн |
|---|---|
| `v_orders_safe` (select=number, limit=1) | **401** (`www-authenticate: Bearer`, server postgrest/12.2.3) |
| `ops_deploy_log` (сүүлийн 1 мөр) | **401**, бие: `{"code":"42501","details":null,"hint":null,"message":"permission denied for table ops_deploy_log"}` |
| `employees` (select=*, limit=1) | **401** (хүлээгдэж байсан 403 биш) |

- Сүлжээ нээлттэй: прокси `n8n.nomaadcamp.com` руу холбогдсон (`HTTP/1.1 200 Connection Established`), CONNECT 403 гараагүй.
- Гурвуулаа 401 + `www-authenticate: Bearer` (`error="invalid_token"`-гүй) = хүсэлтэд Authorization толгой огт хүрээгүй → anon эрхээр очсон.
- Шалтгаан: энэ сессийн орчинд **network secret бүртгэлгүй** (`network_secrets: []`). Хэрэглэгчийн бусад 4 үүлэн орчинд ч network secret алга.
- `employees` 403 биш 401 гарсан нь хүсэлт нэвтрээгүйгээс — хаалттай хүснэгтийн шалгалт токен ажилласны дараа л утга учиртай.

## 2. Машин

| | |
|---|---|
| `nproc` | 4 |
| `free -h` | Mem 15Gi нийт, 15Gi сул; Swap 0B |
| `df -h / /tmp $HOME` | гурвуулаа нэг диск: 252G, ашигласан 8.8G, **сул 60G** (13%) |
| `uname -m` | x86_64 |

## 3. ffmpeg

- Урьдчилан суулгасан: `/usr/bin/ffmpeg` — `ffmpeg version 6.1.1-3ubuntu5`. Суулгах шаардлагагүй (apt/pip оролдоогүй).

## 4. Видео кодлох хурд (1920x1080, 30fps, 120с, libx264 medium crf20 + aac)

| | |
|---|---|
| real | **44.742 с** (≈2.7× бодит хурдаас хурдан) |
| user / sys | 2м40.5с / 2.3с (4 цөм бүрэн ачаалагдсан) |
| Файл | 123,655,876 байт (118M), урт 120.000 с |

- Тооцоо: 20 минутын 1080p ≈ 7.5 минутад кодлогдоно (ижил тохиргоо). Тест эх сурвалж нь `testsrc2` (зохиомол) — бодит бичлэг, шүүлтүүр, давхарга нэмбэл удааширна.

## 5. Диск бичих (10 GB)

- `fallocate -l 10G /tmp/big` → амжилттай (0.008 с, `dd` хэрэг болоогүй).
- Үүсгэсний дараа `df -h /tmp`: ашигласан 19G, сул 50G.
- Устгасны дараа: ашигласан 8.8G, сул 60G.

## 6. Татах хурд ба хаалт

| Хаяг | Үр дүн |
|---|---|
| github.com BtbN FFmpeg-Builds tar.xz (-L) | **200**, 77,091,730 байт/с (≈77 MB/с), 65,010,608 байт 0.84 с-д |
| https://www.youtube.com | `curl: (56) CONNECT tunnel failed, response 403` — **хаалттай** (орчны сүлжээний жагсаалтад байхгүй) |
| https://pub-test.r2.dev | `curl: (56) CONNECT tunnel failed, response 403` — **хаалттай** (орчны сүлжээний жагсаалтад байхгүй) |
