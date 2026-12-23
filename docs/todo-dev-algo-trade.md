# Todo List Pengembangan Bot Algo Trade BTC Futures di Lighter

Daftar kerja (*todo list*) ini disusun berurutan dari awal hingga bot layak dijalankan memakai dana asli di **Lighter**, berdasarkan laporan riset `laporan-riset-bot-btc-lighter.md`. Seluruh item bersifat **kuantitatif**: sebuah tugas hanya boleh dicentang (`[x]`) jika angka targetnya benar-benar tercapai, bukan berdasarkan perasaan atau penilaian subjektif.

> **Aturan Main Gerbang (*Go / No-Go Gate*)**
> - Dilarang melompat ke kelompok berikutnya sebelum **100% item** di kelompok sebelumnya berstatus `[x]`.
> - Jika suatu tahap gagal mencapai ambang batas angka, perbaiki di tahap tersebut lalu ulangi pengujian.

---

## Kelompok 1: Fondasi Proyek, Keamanan, & Koneksi Dasar Lighter

- [x] **1.1 Struktur repositori & pemisahan rahasia**: Pisahkan kode menjadi minimal `5` modul terpisah (`data`, `router`, `strategies`, `risk`, `execution`) dan simpan *API private key* hanya di `.env` — **Target**: `0` kunci privat/rahasia terlacak di `git status` atau riwayat *commit*.
- [x] **1.2 Sub-akun khusus bot di Lighter**: Buat tepat `1` sub-akun khusus bot (dari maksimal `4` sub-akun akun Standard) agar dana utama terpisah — **Target**: `1` `account_index` khusus bot terverifikasi dan `0%` saldo utama berada di sub-akun uji.
- [x] **1.3 Instalasi SDK & pengambilan spesifikasi pasar dinamis**: Pasang `lighter-python` dan tarik metadata BTC dari `/api/v1/orderBookDetails` saat startup — **Target**: `0` angka `market_id`, `price_decimals`, dan `size_decimals` yang ditulis manual (*hard-coded*); nilai terbaca otomatis cocok dengan spesifikasi aktif (`price step = 0.1`, `amount step = 0.00001`).
- [x] **1.4 Konversi bilangan bulat (*integer scaling*)**: Buat fungsi konversi harga & ukuran order ke *integer* sesuai desimal pasar — **Target**: `100%` lulus minimal `10` *unit test* pembulatan harga/ukuran tanpa *error* presisi desimal.
- [x] **1.5 Kunci *Isolated Margin* & *Leverage* di Testnet**: Jalankan `SignUpdateLeverage` di `https://testnet.zklighter.elliot.ai` dengan `marginMode = 1` (*Isolated*) dan `fraction = 3333` (`3x`) atau `2000` (`5x`), lalu baca ulang status dari API — **Target**: `100%` hasil baca ulang mengonfirmasi `marginMode == 1` dan *leverage* `<= 5x`.

**Gerbang Lulus Kelompok 1**: `5/5` item lulus, `0` rahasia bocor, dan `marginMode == 1` terkonfirmasi dari API Testnet.

---

## Kelompok 2: Pipeline Data Historis & Audit Kualitas Data

- [x] **2.1 Pengumpulan data historis BTC Perpetual**: Tarik data *candle* kontrak **BTC perpetual** (bukan *spot*) untuk `3` *timeframe* (`15m`, `1h`, `4h`) beserta riwayat `funding_rate` per jam dan `open_interest` — **Target**: rentang data minimal `>= 3` tahun (`>= 1.095` hari; ideal `>= 5` tahun / `>= 1.825` hari) yang mencakup minimal `1` *bull market* dan `1` *bear market* (termasuk 2022).
- [x] **2.2 Audit kebersihan data**: Jalankan skrip validasi otomatis pada seluruh berkas data — **Target**: `0` timestamp duplikat, `0` baris `NaN`/`Inf`, `0` bar dengan `high < low`, `100%` zona waktu `UTC`, dan celah *candle* hilang `< 0.1%` dari total bar (dengan `0` celah yang dibiarkan tanpa penandaan).
- [x] **2.3 Periode pemanasan indikator (*warmup*)**: Atur agar tidak ada sinyal yang diproses sebelum data historis cukup — **Target**: minimal `>= 150` *candle* `4H` pertama (`>= 600` jam) dipakai khusus pemanasan ADX/EMA dan menghasilkan tepat `0` transaksi.
- [x] **2.4 Penguncian pembagian data 2 lapis (*Nested Split*: Outer Test/Holdout + Inner Purged Walk-Forward Train/Val)**: Bagi dan kunci metode split di file konfigurasi sebelum optimasi dimulai — **Target**:
  - **Lapisan Luar (*Outer Split*)**: `80%` awal sebagai area riset (`Train + Validation`) dan `20%` terakhir (kronologis, mis. `12` bulan terakhir) sebagai **Test / Uji Buta (*Holdout*)** dengan penghitung akses dikunci di `0` kali selama riset.
  - **Lapisan Dalam (*Inner Purged Rolling Walk-Forward*)**: pada `80%` area riset, buat jendela bergeser **`train = 12` bulan → `val = 3` bulan** (geser per `3` bulan, menghasilkan `>= 8` lipatan/*fold* validasi), dengan ***Purge Gap* `>= 24` jam** (`>= 1×` durasi tahan maksimal transaksi) di setiap batas *train→val* agar `0` transaksi tumpang tindih; **dilarang** memakai *random/shuffled split* (`0` pengacakan urutan waktu).

**Gerbang Lulus Kelompok 2**: `4/4` item lulus, data `>= 3` tahun bersih (`< 0.1%` gap), dan tanggal *Holdout* terkunci di konfigurasi.

---

## Kelompok 3: Simulator Backtest Jujur (Anti-Ilusi)

- [x] **3.1 Eksekusi ketat `T+1` (anti *look-ahead bias*)**: Pastikan sinyal hanya dihitung setelah *candle* tutup dan masuk pada `open` *candle* berikutnya — **Target**: lulus *unit test* anti-intip (mengubah harga *candle* masa depan menghasilkan tepat `0` perubahan sinyal pada *candle* sebelumnya).
- [x] **3.2 Aturan *intra-bar* pesimistis**: Atur logika saat *Stop-Loss* dan *Take-Profit* sama-sama tersentuh dalam `1` *candle* — **Target**: `100%` kasus ambigu dicatat sebagai **SL kena duluan** (lulus minimal `5` *unit test* skenario *intra-bar*).
- [x] **3.3 Model biaya, *funding*, *slippage*, & jeda**: Meskipun akun Standard Lighter memiliki `fee = 0.00%`, tetap masukkan beban nyata ke simulator — **Target**: `100%` posisi terbuka saat pergantian jam dipotong/ditambah `funding_rate` historis, order *taker* diberi `slippage = 0.02%–0.05%` per sisi + simulasi jeda `300 ms`.
- [x] **3.4 Laporan diagnostik terpisah**: Buat ringkasan otomatis hasil simulasi — **Target**: setiap *run* wajib mencetak `8` angka sekaligus: hasil kotor (`R` & `%`), total beban `funding` (`R`), total beban `slippage` (`R`), hasil bersih (`R` & `%`), jumlah trade `LONG`, jumlah trade `SHORT`, persen waktu terpakai (*exposure*), dan nilai `1R` terhadap modal.

**Gerbang Lulus Kelompok 3**: `4/4` item lulus dan `100%` *unit test* anti-*look-ahead*, *intra-bar*, serta perhitungan *funding* berhasil (`0` gagal).

---

## Kelompok 4: Manajemen Risiko, *Compounding*, & Rem Darurat

- [x] **4.1 Rumus ukuran posisi berbasis `1R`**: Implementasikan `Ukuran ($) = (Modal × f) ÷ Jarak SL` dengan nilai `f` awal di rentang `0.5%–1.0%` — **Target**: `100%` transaksi memiliki proyeksi rugi maksimal saat SL `<= 1.0%` dari ekuitas aktif (sebelum *slippage* ekstrem).
- [x] **4.2 Batas *leverage*, margin, & *Liquidation Buffer***: Kunci batas keras di modul risiko sebelum order dikirim — **Target**: *leverage* maksimal `<= 3x` (*Long*) dan `<= 5x` (*Short*), `marginMode == 1` (*Isolated*), pemakaian jaminan per posisi `<= 50%` saldo bebas, dan jarak harga likuidasi `>= 2.0×` jarak *Stop-Loss* pada `100%` transaksi.
- [x] **4.3 Batas harian & anti-*overtrading***: Pasang pembatas frekuensi dan kerugian harian — **Target**: maksimal `1–3` transaksi BTC per `24` jam (`max_trades_per_day <= 3`; *override user: `5` transaksi/24 jam di `config/default.yaml`*), batas rugi harian `<= 3.0%` (otomatis jeda `24` jam jika tersentuh), dan jeda otomatis `>= 6` jam setelah `4` rugi beruntun.
- [x] **4.4 *Compounding* aman (*HWM Ratchet*)**: Implementasikan pembaruan modal risiko berbasis puncak tertinggi (*High-Water Mark* / HWM) — **Target**: `0%` penyisihan profit saat ekuitas `< HWM`; saat menembus puncak baru (`ekuitas > HWM`), tepat `30%–50%` dari selisih profit di atas HWM disisihkan ke cadangan dan `50%–70%` digulung ke modal kerja.
- [x] **4.5 *Drawdown Throttle* (rem gas bertahap)**: Terapkan pengali risiko otomatis sesuai penurunan dari puncak HWM — **Target**: DD `< 5%` → `1.00×`, DD `5%–<10%` → `0.75×`, DD `10%–<15%` → `0.50×`, dan DD `>= 15%` → `0.00×` (henti total buka posisi baru).
- [x] **4.6 Pengujian modul risiko**: Tulis *unit test* untuk seluruh batas di atas — **Target**: `100%` lulus minimal `15` skenario uji batas (termasuk skenario rugi harian `3.1%`, DD `15.1%`, dan *buffer* `< 2.0×` yang wajib ditolak `100%`).

**Gerbang Lulus Kelompok 4**: `6/6` item lulus, `0` celah yang memungkinkan transaksi melanggar `leverage`, `buffer`, atau `DD >= 15%`.

---

## Kelompok 5: Router Cuaca Pasar Deterministik & 6 Modul Strategi (`3 × 2`)

- [x] **5.1 Implementasi 4 sensor cuaca pasar (hanya *candle* `4H` tutup)**: Hitung `ATR z-score` (terhadap rata-rata `50` bar tanpa memasukkan bar terakhir), persentil *funding* `180` hari, `ADX(14)` + `EMA(20/50/200)`, serta `Choppiness Index` / `Hurst Exponent` — **Target**: `0` sinyal dihitung dari *candle* yang belum selesai tutup dan `0` nilai `NaN` setelah bar ke-`150`.
- [x] **5.2 Urutan prioritas *State Machine* deterministik**: Kunci urutan pengecekan ketat: (1) `HIGH_VOL_CHAOS` (`ATR z-score >= 2.0` atau `ATR > 1.5× ATR_MA50`) → `NO TRADE`; (2) `FUNDING_EXTREME` (persentil *funding* `180`h `< 10%` atau `> 90%`) → Strategi #3; (3) `TRENDING` (`ADX >= 25` & EMA searah) → Strategi #1; (4) `RANGING` (`ADX < 20` & `Chop > 61.8` atau `Hurst < 0.45`) → Strategi #2; (5) zona abu-abu `20 <= ADX < 25` → pertahankan status lama — **Target**: `100%` *candle* terpetakan ke tepat `1` dari `4` status valid (tidak pernah `2` strategi aktif bersamaan).
- [x] **5.3 Kunci *Hysteresis* pergantian strategi**: Wajibkan status kandidat yang sama bertahan selama **`3` *candle* `4H` berturut-turut** (`hysteresis_bars == 3`) sebelum mengganti strategi aktif — **Target**: `0` pergantian strategi terjadi dari `1–2` *candle* sesaat, dan `0` *hysteresis* diterapkan pada *Stop-Loss* maupun *kill-switch* (rem darurat tetap `0` bar jeda).
- [x] **5.4 Enam modul strategi terpisah (`3 keluarga × 2 arah`)**: Bangun `1` mesin utama dengan konfigurasi terpisah untuk `TrendPullback_Long`, `TrendPullback_Short`, `MeanRev_Long`, `MeanRev_Short`, `FundingSqueeze_Long`, dan `FundingSqueeze_Short` — **Target**: `100%` modul memiliki SL `1.5×–2.5× ATR`, target minimal `>= 1.5R`, aturan *break-even* di `+1.0R`, *time stop* `4–8` *candle* (atau `4–24` jam untuk #3), dan `reduceOnly == True` pada seluruh order keluar.
- [x] **5.5 Verifikasi determinisme penuh**: Jalankan simulator `2` kali pada data dan konfigurasi yang persis sama — **Target**: `100%` daftar transaksi, waktu masuk/keluar, dan PnL akhir identik (`selisih == 0.00`).

**Gerbang Lulus Kelompok 5**: `5/5` item lulus, `100%` deterministik (`selisih == 0.00`), dan `0` bentrok antar-strategi.

---

## Kelompok 6: Validasi Statistik, Anti-*Overfitting*, & Uji Siksa

- [x] **6.1 Kecukupan jumlah sampel & keseimbangan arah**: Cek hasil gabungan pada data Latih + Validasi — **Target**: total transaksi `>= 150` (target ideal `>= 300`), proporsi `LONG >= 30%` dan `SHORT >= 20%` dari total trade, serta `>= 20` transaksi terjadi pada tahun *bear market* (2022).
- [x] **6.2 Validasi *Purged Walk-Forward* (`80%` area riset: `Train` → `Validation`)**: Jalankan jendela bergeser (`train = 12` bulan → `val = 3` bulan, *purge gap* `>= 24` jam, minimal `>= 8` *fold* validasi) sesuai konfigurasi item `2.4` — **Target gabungan seluruh *fold* Validasi**: `Expectancy > 0R`, `Profit Factor >= 1.30` (target `>= 1.50`), `Sharpe Ratio >= 1.0` (wajib diaudit ulang jika `> 3.0`), `Calmar Ratio >= 0.8`, `Max Drawdown <= 25%` (batas keras `<= 30%`), minimal `>= 60%` *fold* positif, dan penurunan Sharpe Train→Val `<= 40%`.
- [x] **6.3 Uji Monte Carlo & kalibrasi `dd95`**: Acak urutan transaksi OOS minimal `1.000` kali — **Target**: persentil ke-95 *max drawdown* (`dd95`) `<= 30%`; jika `dd95 > 25%`, turunkan nilai `1R` hingga `dd95 <= 25%`.
- [x] **6.4 Uji sensitivitas parameter**: Geser masing-masing parameter utama sebesar `-20%`, `-10%`, `+10%`, dan `+20%` — **Target**: minimal `>= 75%` varian hasil pergeseran tetap mencatat `Expectancy > 0R` dan `Profit Factor >= 1.10`.
- [x] **6.5 Uji biaya pesimistis (2× *slippage*)**: Jalankan ulang simulasi dengan *slippage* digandakan (`0.10%` per sisi) + *funding* penuh — **Target**: strategi tetap menghasilkan `Expectancy > 0R` dan `Profit Factor >= 1.05`.
- [x] **6.6 Pencatatan jumlah percobaan (*trial count*)**: Log setiap kombinasi parameter yang pernah diuji ke file audit — **Target**: `100%` percobaan tercatat dengan angka `N` eksplisit (usahakan `N <= 50` varian terarah, bukan ribuan tebakan acak).
- [ ] **6.7 Ujian Buta (*Holdout*)**: Setelah semua parameter dibekukan dan lulus di data Riset, jalankan pada data *Holdout* (`20%` terakhir) — **Target**: `Sharpe Ratio >= 0.8`, `Profit Factor >= 1.20`, `Expectancy > 0R`, `Max Drawdown <= 30%`, dan *Win Rate* `>= 50%` (*override tertulis user 2026-12-21: setelah `trial-014` gagal, diizinkan maksimal `3` kali cek ulang `M1–M3` khusus untuk kandidat beku yang sudah lulus Kontrak Target Riset, tanpa menala parameter di Holdout*).

**Gerbang Lulus Kelompok 6**: `7/7` item lulus termasuk Ujian Buta (`Holdout` dibuka tepat `1` kali). Jika gagal, strategi dirombak dari Kelompok 5.

---

## Kelompok 7: Mesin Eksekusi Lighter, 5 *Guardrails*, & *Paper Trading* Testnet

> Status implementasi (2026-12-23, jalur `src/algo_trade_btc/live/`): komponen 7.1–7.6 dibangun dan lolos test offline; **7.1 `[x]`** (sesi DRY_RUN live) dan **7.2 `[x]`** (dua skenario smoke Testnet live, mid ter-*script*, ukuran minimum — bukti `trial-042`–`trial-044`); **7.4 `[x]`** (test offline). Sisa item (`7.3`, `7.5`, `7.6`) tetap `[ ]`: target angkanya (waktu pasang SL/TP, kill 3x di Testnet, uji 30 hari) butuh jalur *engine* mode `TESTNET` (penanganan posisi/fill, ekuitas, pemulihan) yang belum lengkap, lalu sesi *live* yang dijalankan user (izin API per GEMINI.md). Mode aktif saat ini: `DRY_RUN` paper trading (`EXECUTION_MODE` di `.env`, perintah di README); sesi `TESTNET` masih ditolak di startup; `MAINNET` ditolak keras (Kelompok 6/8).

- [x] **7.1 Koneksi WebSocket & kendali *rate limit*** *(selesai & terbukti live 2026-12-22, sesi DRY_RUN Testnet ~5 menit: 1 koneksi, **0 reconnect**, ping klien 5/5 dijawab pong server (interval 60 s), 57 pesan stream diproses, total **3 panggilan REST** sejak startup — jauh di bawah plafon 45/menit; jendela: `live/ws_client.py`, `live/rate_limit.py`, stat periodik di `live/runner.py`)*: Implementasikan `WsClient` (`candle` + `market_stats`) dengan *ping/pong* setiap `<= 90` detik (batas server `120` detik), *auto-reconnect* `<= 5` detik, dan pembatas REST — **Target**: pemakaian REST tercatat `<= 45 req/menit` (di bawah batas `60 req/menit` akun Standard) dan `0` putus koneksi tanpa *reconnect* otomatis.
- [x] **7.2 *Bounded Post-Only Chaser* (anti-*immediacy*)** *(selesai & terbukti live 2026-12-23, dua skenario smoke Testnet dengan mid ter-*script* dan ukuran minimum (`live/smoke_72.py`, bukti `trial-042`–`trial-044` di `experiments/log.jsonl`): skenario `replace` 2× PASS — `0` market order (`limit`+`post-only` terkonfirmasi sisi bursa), harga tertinggi tepat di cap `0.05%`, `5` keputusan replace lalu `ChaserExhausted`, jeda antar-create minimum `6.2` s, tiap create didahului cancel, order aktif akhir `0`; skenario `timeout` PASS — `1` create `1` cancel, cancel mendarat di `1.800.827` ms (window `1.800.000–1.805.000`), `ChaserTimeout`, sisi bursa `type=limit`, `time_in_force=post-only`, `status=canceled`)*: Implementasikan order *entry* `Post-Only` (`timeInForce = 2`) dengan batas ketat — **Target**: `max_slippage <= 0.05%`, `max_replace_count <= 5`, jeda antar-ubah `>= 5` detik, *timeout* `<= 2` *candle* `15m` (lalu batal bersih), `0` penggunaan *market order* untuk *entry*, dan `100%` melakukan *reconcile* status order sebelum mengganti (`0` order ganda).
- [ ] **7.3 Order terpaket `Grouped OTOCO` & SL berbasis `markPrice`** *(implementasi selesai: SL stop-market `markPrice` + TP limit `reduceOnly` via `submit_protection`; ukuran waktu pasang `<= 3` detik baru terukur saat live)*: Pasang *entry* bersama SL (`stop-market`, pemicu `markPrice`, `reduceOnly = True`) dan TP (`reduceOnly = True`) — **Target**: `100%` posisi yang terbuka memiliki pasangan SL & TP aktif di server dalam `<= 3` detik sejak terisi.
- [x] **7.4 Implementasi 5 *Position Guardrails* + SQLite + Telegram** *(selesai & lulus test offline: seluruh threshold di bawah terbukti di `tests/test_guardrails.py` + `tests/test_live_engine.py`; pengawas dievaluasi per tick market data — lebih rapat dari pemindaian 60 detik; SQLite WAL di `live/state_store.py`; Telegram opsional di `live/telegram.py`)*: Aktifkan seluruh pengawas otomatis dan simpan state ke SQLite — **Target**:
  - `liq_proximity`: peringatan di jarak `10%`, kurangi posisi `50%` di `5%`, tutup `100%` di `2%` dari harga likuidasi.
  - `no_tpsl`: pemindaian tiap `60` detik; posisi tanpa SL/TP aktif `> 5` menit otomatis dipasang ulang/ditutup.
  - `margin_usage`: tolak order baru `100%` jika margin terpakai `> 80%` ekuitas.
  - `funding_bleed`: jika proyeksi *funding* `> 33%` dari `1R` dolar → kecilkan posisi `50%` atau tutup lebih cepat.
  - `stale_order`: batalkan otomatis order *limit* gantung jika jarak dari *mid price* `> 3%` atau umur `> 12` jam.
- [ ] **7.5 Uji tahan mati lampu (*crash recovery*)** *(recovery SQLite teruji 3x in-process di `tests/test_live_engine.py` tanpa posisi ganda; uji `kill` saat posisi terbuka di Testnet menunggu sesi live)*: Matikan proses bot secara paksa (`kill`) sebanyak `3` kali saat posisi terbuka di Testnet — **Target**: `3/3` percobaan pulih dari SQLite + sinkronisasi API dalam `<= 10` detik dengan `0` posisi ganda dan `0` hilangnya status *hysteresis* atau hitungan trade harian.
- [ ] **7.6 *Paper Trading* / Testnet Lighter minimal `30` hari** *(fitur paper trade siap dipakai: `uv run python -m algo_trade_btc.live.runner`, start/stop bebas, state SQLite, entri sesi ke `experiments/log.jsonl` dengan `holdout_access_count: 0`)*: Jalankan bot non-stop di Testnet memakai data pasar *live* — **Target lulus 30 hari**:
  - Durasi `>= 30` hari kalender dan minimal `>= 20` transaksi selesai.
  - `Uptime >= 99.0%`, `0` error fatal tak tertangani, `0` pelanggaran `marginMode != 1`, `0` posisi ganda, dan `0` kegagalan pasang SL akibat `HTTP 429`.
  - Rasio terisi order *maker* (*fill rate*) `>= 70%` dari sinyal yang dieksekusi.
  - Selisih rata-rata harga eksekusi & PnL antara Testnet vs *replay backtest* di `30` hari yang sama `<= 0.05%` per trade (atau deviasi total PnL `<= 15%`).

**Gerbang Lulus Kelompok 7**: `6/6` item lulus dan periode `>= 30` hari di Testnet bersih (`0` bug eksekusi, `fill rate >= 70%`).

---

## Kelompok 8: Go-Live Modal Mikro di Mainnet & Syarat Naik Kelas (*Scaling*)

- [ ] **8.1 Aktivasi sub-akun Mainnet modal mikro**: Deposit modal percobaan `<= 5%` dari total dana siap risiko Anda (mis. `$50–$200`) ke sub-akun khusus bot di `https://mainnet.zklighter.elliot.ai`, kunci `1R = 0.5%`, `leverage <= 3x` (*Long*) / `<= 5x` (*Short*), dan `marginMode == 1` — **Target**: `100%` parameter risiko terverifikasi di log startup sebelum transaksi pertama.
- [ ] **8.2 Masa percobaan *Live* Modal Mikro (`>= 60` hari)**: Jalankan bot dengan uang nyata tanpa intervensi manual terhadap sinyal — **Target lulus 60 hari**:
  - Durasi `>= 60` hari kalender dan minimal `>= 30` transaksi nyata.
  - `0` kejadian likuidasi paksa dan `0` kegagalan pemasangan SL `reduceOnly`.
  - `Max Drawdown` nyata `< 15%` (tidak pernah menyentuh *kill-switch* total).
  - `Expectancy` bersih nyata `> 0R` sesudah seluruh *funding* dan *slippage* asli.
  - Selisih harga eksekusi rata-rata nyata vs *replay backtest* periode yang sama `<= 0.05%` per trade dan *maker fill rate* `>= 70%`.
  - Terkumpul `>= 8` laporan audit mingguan beruntun (mencatat *fill rate*, *slippage*, *funding*, DD, dan perbandingan vs *backtest*).
- [ ] **8.3 Syarat kuantitatif naik modal (*Level-Up Rule*)**: Bot baru boleh dinaikkan modalnya atau `1R`-nya (mis. `0.5%` → `0.75%` → `1.0%`) jika syarat berikut terpenuhi — **Target**: ekuitas bertahan `>= +10%` di atas level dasar selama `>= 30` hari berturut-turut, kenaikan modal dibatasi maksimal `+25%–+50%` per tahap (dilarang menggandakan `2×` sekaligus), dan segera hitung ulang ukuran lot setelah setiap perubahan saldo (`0` transaksi memakai saldo lama).
- [ ] **8.4 Aturan penghentian darurat permanen (*Circuit Breaker*)**: Jika kapan pun saat *live* terjadi `Max Drawdown >= 15%`, atau deviasi *slippage* nyata `> 2×` asumsi *backtest* selama `>= 10` transaksi beruntun — **Target**: bot otomatis berhenti (`0×` risiko) dalam `<= 5` detik, mengirim peringatan Telegram, dan **wajib** kembali ke Kelompok 6 sebelum dinyalakan lagi.

**Gerbang Lulus Akhir (Layak Pakai Dana Utama)**: `4/4` item Kelompok 8 terpenuhi (`>= 60` hari *live* mikro, `>= 30` trade nyata, `0` likuidasi, `DD < 15%`, `Expectancy > 0R`).
