# Panduan Riset: Merancang Bot Algo Trade BTC Futures di Lighter (Long & Short)

Laporan ini diperbarui berdasarkan hasil diagnosis nyata bot lama Anda dan seluruh pertanyaan lanjutan yang Anda berikan. Setiap penjelasan ditulis dengan bahasa sederhana—maksimal tiga kalimat per bagian atau berupa poin—dan setiap istilah khusus disertai arti singkat.

> [!NOTE]
> **Ringkasan Metodologi & Alat Riset**
> - Riset memadukan dokumentasi resmi **Lighter**, dokumentasi SDK `lighter-python` di **DeepWiki** (via indeks Context7), jurnal akademik melalui **Consensus** dan **Firecrawl Research (arXiv)**, serta panduan praktisi melalui **Exa**.
> - Laporan ini bersifat edukasi dan perancangan sistem, bukan saran investasi.
> - Seluruh spesifikasi Lighter (biaya, *leverage*, API) merujuk dokumentasi publik per Desember 2026 dan wajib dicek ulang ke endpoint aktif sebelum memakai uang sungguhan.

---

## 1. Diagnosis Nyata Bot Lama Anda (`cryptoquant-btc`): Kenapa 5 Tahun Cuma Untung ~5%?

Berdasarkan hasil pengecekan asli Anda (`2021-09-01` s.d. `2026-11-30`, `5,24` tahun) pada `rubric.yaml` (`v1.8.0`), tebakan kita terjawab jelas! **Kualitas sinyal per transaksi sebenarnya tidak jelek**, tetapi ada tiga faktor teknis yang membuat untung totalnya tampak kecil.

### Bedah Angka Diagnostik Bot Lama Anda

| Metrik Bot Lama Anda | Angka Nyata | Arti Sederhana |
| --- | --- | --- |
| Total transaksi | **31 kali** (`29 LONG`, `2 SHORT`) | Sampel jauh di bawah 100—secara statistik belum cukup meyakinkan. |
| Modal terpakai (*exposure*) | **53,11%** (`1.017` / `1.915` hari) | Modal tidak tidur; rata-rata 1 posisi ditahan **~32,8 hari** (*swing trading*, bukan *day trading*). |
| Rasio untung : rugi | **3,62×** (`+2,32R` vs `-0,64R`) | Sangat bagus! Dengan *win rate* `41,9%`, bot ini sudah punya keunggulan kotor positif. |
| Total hasil (`R`) | **`+18,63R` bersih** (`+21,34R` kotor) | Potongan *fee* `0,40R`, tetapi potongan ***funding* `2,32R` (~11% untung kotor)**! |
| Sebaran per tahun | `2023 (+7,59R)`, `2024 (+10,02R)` | Tahun **2022 = `0` trade** (melewatkan *bear market*), 2025 (`-1,12R`), 2026 (`+0,83R`) datar. |

### Misteri Terjawab: Kenapa `+18,63R` Hanya Jadi ~5%?
- **Ukuran `1R` terlalu kecil (atau tanpa *compounding*)**: Jika `+18,63R` selama 5 tahun hanya menghasilkan ~5% profit, artinya risiko `1R` Anda rata-rata hanya sekitar **`~0,27%` dari modal** per transaksi (bukan `1%`).
- **Perhitungan kasar**: Jika sinyal yang sama persis dijalankan dengan risiko **`1R = 1%` modal** + *compounding* (menggulung untung), hasil `+18,63R` saja sudah mendekati **~19%–20%**—sebelum menambah jumlah transaksi.
- **Jumlah transaksi terlalu sedikit & timpang arah**: Hanya ada **31 trade** dan hanya **2 SHORT** dalam 5,24 tahun (0 transaksi di 2022), sehingga bot tidak memanen peluang saat BTC jatuh maupun saat *day trading* normal.
- **Catatan penting soal *fee* vs *funding* & *slippage***: Benar, di akun Standard Lighter komisi transaksi (*fee*) adalah **0%**. Namun di *backtest* pun Anda **tetap wajib menghitung *funding* (sewa posisi berkala) dan *slippage* (selisih harga eksekusi)**—bukti nyatanya, pada bot lama Anda *funding* memakan `2,32R`, hampir 6× lebih besar dari *fee*!

### Daftar Cek untuk Evaluasi Versi Bot Berikutnya
- Targetkan minimal **150–300+ transaksi** agar hasil bisa dipercaya secara statistik.
- Pastikan sisi **LONG dan SHORT** keduanya teruji dengan sampel memadai (bukan 29 vs 2).
- Selalu pisahkan laporan: hasil **sebelum biaya**, **sesudah *funding***, dan **sesudah simulasi *slippage*** + jeda eksekusi.
- Catat berapa persen nilai `1R` terhadap modal dan apakah *compounding* aktif.

---

## 2. Karakteristik Platform Lighter & Arah Desain Bot Anda

**Lighter** adalah bursa terdesentralisasi (*DEX*, bursa kripto di atas *blockchain* berbasis *zero-knowledge rollup* yang cepat dan terverifikasi) dengan sistem buku pesanan (*order book*). Berdasarkan diskusi kita, target desain bot Anda adalah ***day trading* BTC frekuensi menengah (15m–4H) dengan batas maksimal trade per hari** (mis. `1–3` trade/hari) dan wajib ***isolated margin***.

### Spesifikasi Penting BTC Perpetual Futures di Lighter
Sumber resmi: [Contract Specifications](https://docs.lighter.xyz/trading/contract-specifications), [Trading Fees](https://docs.lighter.xyz/trading/trading-fees), [Funding](https://docs.lighter.xyz/trading/funding), dan [Liquidations](https://docs.lighter.xyz/llms-full.txt).

| Aspek | Nilai / Aturan (Lighter Core) | Arti Sederhana untuk Bot Anda |
| --- | --- | --- |
| Langkah harga / ukuran | `0.1` USD / `0.00001` BTC | Harga kelipatan \$0,1; ukuran minimal sangat kecil. |
| *Leverage* maksimal | `50x` (IMR `2%`) | Bisa pinjam besar, tapi **wajib dibatasi** di kode (mis. `3x–5x`). |
| Batas *margin* pemeliharaan | MMR `1.2%`, CMR `0.8%` | Sentuh batas ini → posisi dipaksa tutup (*liquidation*). |
| Denda likuidasi | Hingga `1%` ke dana asuransi (LLP) | Likuidasi selalu merugikan tambahan. |
| Periode *funding* | **Setiap 1 jam** (skala 8 jam) | *Long* bayar *short* saat *funding* positif, dan sebaliknya. |
| Pemicu SL / TP | `markPrice` (harga acuan wajar) | Lebih kebal dari jarum harga sesaat (*wick*). |
| Biaya akun **Standard** | **0% *maker* / 0% *taker*** | Gratis order biasa (TWAP/RFQ kena `0.01%`). |
| Jeda waktu (*latency*) Standard | **Maker `0 ms`**; Taker & Cancel **`300 ms`** | Cocok untuk *day trade* menengah dengan order *limit Post-Only*. |
| Batas *rate limit* Standard | **60 request/menit** (REST) | Jangan spam ubah/batal order terlalu sering; batasi trade/hari. |
| Sub-akun Standard | Hingga **4 sub-akun** | Bisa dipakai untuk memisahkan modal bot dari dana utama. |

### Pengaturan *Isolated Margin* & API `lighter-python`
Berdasarkan [Signing Transactions](https://docs.lighter.xyz/developers/integration-guides/signing-transactions) dan repositori resmi [`elliottech/lighter-python`](https://github.com/elliottech/lighter-python) (serta indeks [DeepWiki](https://deepwiki.com/elliottech/lighter-python/6.1-creating-and-managing-orders)):

- **Wajib aktifkan *Isolated Margin* lewat API** sebelum membuka posisi pertama, lalu baca ulang statusnya untuk konfirmasi:
  - Fungsi `SignUpdateLeverage(marketIndex, fraction, marginMode, ...)`: isi **`marginMode = 1`** untuk ***Isolated Margin*** (`0` = Cross Margin).
  - Rumus `fraction = 10000 / leverage`: untuk **`3x`** isi `3333`, untuk **`5x`** isi `2000`.
  - Menambah/mengurangi jaminan posisi *isolated*: `SignUpdateMargin(marketIndex, usdcAmount, direction, ...)` (`1` = tambah, `0` = tarik).
- **Order terpaket (*Grouped Orders*: OTO/OCO/OTOCO)**: Memasang *entry* sekaligus *Stop-Loss* dan *Take-Profit* dalam **1 transaksi** sehingga menghemat jatah `60 req/menit`.
- **Data *real-time* WebSocket**: Kanal `candle/{market_id}/{resolution}` (`1m`–`1d`) dan `market_stats/{market_id}` (memuat `index_price`, `mark_price`, `open_interest`, `current_funding_rate`, dan `premium`).
- **Tipe angka & *market ID***: Harga dan ukuran wajib dikonversi ke **bilangan bulat (*integer*)** sesuai `price_decimals` dan `size_decimals` dari endpoint `/api/v1/orderBookDetails` (jangan *hard-code* ID pasar).
- **Lingkungan uji**: Gunakan *testnet* `https://testnet.zklighter.elliot.ai` sebelum menyentuh *mainnet* `https://mainnet.zklighter.elliot.ai`.

---

## 3. Manajemen Risiko, Eksekusi Aman, & *Compounding*

Riset transaksi asli pada DEX *perpetual* Hyperliquid ([Jia et al., 2026](https://consensus.app/papers/details/w:4700e589-2433-4bb8-9b4f-3ed39c7b6bfb/?utm_source=unknown)) membuktikan tiga penyebab utama trader rugi: **(1) *immediacy* (terburu-buru pakai order *market*)**, **(2) *forced liquidation* (likuidasi paksa)**, dan **(3) biaya transaksi**. Karena Lighter Standard sudah menghapus poin 3, berikut *best practice* teknis untuk mengatasi poin 1 dan 2 serta aturan *compounding* yang aman.

### A. Best Practice Mengatasi Poin #1 (*Immediacy*, *Spread*, & *Slippage*)
Order *market* selalu "membayar" selisih harga (*spread*) dan terkena efek *adverse selection*—riset [Albers et al. (2025)](https://consensus.app/papers/details/w:63d05b96-6658-4d77-bcc6-783cac990c1c/?utm_source=unknown) menunjukkan order *taker* pada transaksi yang seharusnya untung justru sering mendapat harga terisi yang lebih buruk akibat jeda jaringan. Untuk mengatasinya ([Katoshi Docs](https://katoshi.ai/docs/algo-script/exchange); [Siebly Guide](https://siebly.io/ai/order-intent-chaser)):

- **Gunakan mode *Maker-First* (*Post-Only* / ALO / GTX)**: Pasang order *limit* di antrean `best bid` (beli) atau `best ask` (jual) dengan tanda *Post-Only* agar tidak pernah menyeberangi *spread*.
- **Perlakukan penolakan *Post-Only* sebagai cabang normal**: Jika harga bergerak sebelum order masuk, order *Post-Only* otomatis ditolak—bukan error fatal; bot mengecek buku pesanan terbaru lalu memasang ulang bila masih masuk batas harga.
- **Terapkan *Bounded Order Chasing* (pengejaran terbatas)**:
  - Tentukan **`max_slippage`** (batas harga terburuk yang masih rela diterima) dan **`max_replace_count`** (mis. maksimal 3–5 kali geser harga).
  - Jangan ubah order di setiap kedipan harga (*tick*)! Beri jeda minimal (mis. 5–15 detik) agar tidak menabrak jeda `300 ms` cancel/modify dan limit `60 req/menit` di Lighter.
- **Batas waktu (*timeout*) tanpa memaksa**: Jika order *limit* tidak terisi setelah batas waktu (mis. 1–2 *candle* 15m), **batalkan saja dan tunggu sinyal berikutnya**—jangan refleks mengejar dengan *market order* (kecuali *Stop-Loss* darurat!).
- **Filter *spread* & data basi**: Tolak memasang order baru saat *spread* melebar tidak wajar, buku pesanan tampak rusak/silang, atau koneksi WebSocket baru *reconnect*.
- **Satu order aktif & *reconcile* sebelum ganti**: Selalu pastikan status order lama (terisi/batal/sebagian) dari server sebelum mengirim order pengganti agar tidak pernah terjadi posisi ganda.

### B. Best Practice Mengatasi Poin #2 (Likuidasi Paksa)
Dalam *futures*, **likuidasi adalah kegagalan rencana**—*Stop-Loss* adalah rem pilihan Anda, sedangkan likuidasi adalah tabrakan ke tembok dengan denda tambahan ([Omen Blog, 2026](https://omen.trade/blog/how-to-avoid-liquidation)). Riset [Cheng et al. (2021)](https://consensus.app/papers/details/w:f678c41a-a9c3-4f36-8948-7ea6a31e1f7a/?utm_source=unknown) mencatat *leverage* aman BTC untuk menekan risiko panggilan margin harian ke ~1% adalah **`3x` (*Long*) dan `5x` (*Short*)**.

- **Terapkan *Isolated Margin* wajib** (`marginMode = 1`) dan batasi pemakaian jaminan (`max_margin_share`, mis. ≤ 50% saldo bebas per posisi) ([bitra docs](https://bijectivelabs.github.io/bitra/opensource/capital)).
- **Aturan *Liquidation Buffer* ≥ 2×**: Pastikan jarak dari harga masuk ke harga likuidasi minimal **2 kali lebih jauh** daripada jarak ke *Stop-Loss* Anda (sisakan ruang untuk *slippage*, *funding*, dan gejolak).
- **Rumus ukuran posisi (Aturan Risiko `0.5%–1%`)**:
  ```text
  Ukuran Posisi ($) = (Total Modal × Persen Risiko) ÷ Persen Jarak Stop-Loss
  ```
  - Contoh: Modal \$1.000, risiko `1%` (\$10), *Stop-Loss* `2%` → ukuran posisi `$10 ÷ 0.02 = $500` (`0.5x` modal).
- **Pasang 5 pengawas otomatis (*position guardrails*)** selama posisi terbuka (diadaptasi dari [open-broker](https://github.com/aurracloud/open-broker/blob/master/SKILL.md)):
  - **`liq_proximity`**: Jika *mark price* mendekati harga likuidasi (`10%` peringatan, `5%` kurangi posisi sebagian, `2%` tutup darurat).
  - **`no_tpsl`**: Jika posisi terbuka > 5–15 menit tanpa order SL/TP `reduceOnly` yang aktif → pasang ulang otomatis atau tutup darurat.
  - **`margin_usage`**: Peringatan jika jaminan terpakai melebihi `80%` ekuitas.
  - **`funding_bleed`**: Jika biaya *funding* berjalan diproyeksikan memakan > 1/3 dari risiko dolar Anda, kecilkan posisi atau percepat *exit*.
  - **`stale_order`**: Batalkan order *limit* gantung yang sudah tertinggal jauh (mis. > 3%) dari harga saat ini.
- **Hirarki *Stop-Loss***: Gunakan *stop-market* dengan pemicu **`markPrice`** dan **`reduceOnly=True`** sebagai rem darurat (jangan hanya mengandalkan *stop-limit* karena bisa tidak terisi saat harga jatuh tajam).

### C. Best Practice *Compounding* yang Aman dalam Algo Trade
*Compounding* (menggulung keuntungan agar ukuran transaksi ikut tumbuh) adalah kunci mengubah `+18,63R` menjadi pertumbuhan nyata, **tetapi harus disertai rem agar tidak hancur saat *drawdown***. Berikut tiga pendekatan yang direkomendasikan praktisi kuantitatif:

| Metode *Compounding* | Cara Kerja Sederhana | Kelebihan & Kekurangan |
| --- | --- | --- |
| **1. *Fixed-Fractional* Penuh** | Risiko selalu `f%` (mis. `0.5%–1%`) dari modal *saat ini*. | Untung bertumbuh eksponensial & taruhan otomatis mengecil saat rugi, tapi *drawdown* tetap terasa penuh. |
| **2. *Step / Tiered* (Naik Kelas)** | Ukuran `1R` baru naik setelah modal menembus target (mis. +10%–20%) **dan bertahan 1 bulan** ([Algo Special](https://www.algospecial.com/guidelines/withdrawal-and-scaling.php)). | Lebih tenang & mencegah over-sizing karena satu minggu hoki; tumbuh sedikit lebih lambat. |
| **3. *HWM Ratchet / Half Compounding*** (Rekomendasi Utama) | Saat rugi di bawah puncak (*High-Water Mark* / HWM), risiko mengecil. Saat **menembus puncak baru**, 30%–50% profit ekstra disisihkan ke cadangan aman, sisanya digulung ([Rob Carver](https://qoppac.blogspot.com/2016/06/capital-correction-pysystemtrade.html); [5dlibrary](https://5dlibrary.com/books/implied-volatility-skew-vertical-spreads/ratchet/)). | Menjamin penarikan profit tidak pernah menggerus modal kerja dan memberi "gaji" nyata dari puncak baru. |

- **Hindari jebakan *skim* tiap profit trade!** Jangan pernah mengambil sebagian untung dari *setiap transaksi menang* saat akun masih di bawah puncak (HWM). Analisis matematis ([5dlibrary](https://5dlibrary.com/books/implied-volatility-skew-vertical-spreads/ratchet/)) membuktikan hal itu justru merusak modal pemulihan dan membuat akun menyusut dalam jangka panjang.
- **Jangan pakai *Full Kelly***: Karena peluang menang nyata tidak pernah pasti, gunakan maksimal **Seperempat Kelly** atau **`0.5%–1%` tetap per transaksi**—riset [Sukhov (2026)](https://consensus.app/papers/details/w:22128712-d230-4a49-9f04-c595077520d2/?utm_source=unknown) membuktikan koreksi ketidakpastian memangkas *max drawdown* **40%–60%**.
- **Gunakan *Drawdown Throttle* (rem gas otomatis saat terpuruk)** (contoh ilustratif dari [T7 Wealth](https://www.t7wealth.com/risk-management-and-position-sizing) & [edgekit](https://edgekit-docs.vercel.app/tutorials/position-sizing)):
  - *Drawdown* `< 5%` dari puncak → risiko `1.00×` normal.
  - *Drawdown* `5% – 10%` → turunkan risiko ke `0.75×`.
  - *Drawdown* `10% – 15%` → turunkan risiko ke `0.50×`.
  - *Drawdown* `≥ 15%` → **`0×` (berhenti total, evaluasi ulang!)**.
- **Kalibrasi `1R` ke *drawdown* terburuk versi Monte Carlo (`dd95`)**: Jangan mematok `1R` dari *drawdown* masa lalu terbaik; beri diskon keamanan karena masa depan selalu bisa mencetak rekor kalah beruntun lebih panjang.
- **Batas plafon modal (*liquidity cap*) & batas harian**: Tambahkan plafon maksimal nominal order saat modal sudah besar, plus **batas rugi harian `3%`** dan **batas maksimal `1–3` trade BTC/hari**.

---

## 4. Data & Indikator yang Sebaiknya Dikonsumsi Bot

Tidak ada satu indikator tunggal yang andal terus-menerus pada BTC ([Parlika et al., 2026](https://consensus.app/papers/details/w:fcac3257-fb38-44eb-b8fc-af99f3a32faa/?utm_source=unknown); [Akanmu](https://emmanuelakanmu.com/archive/multi-timeframe-btc-perp-engine-architecture)). Kelompokkan indikator menjadi **4 keluarga berbeda** agar bot tidak menghitung informasi yang sama dua kali ([OnTheChain](https://onthecha.in/indicators)):

| Keluarga Data | Contoh Indikator / Metrik | Arti Sederhana |
| --- | --- | --- |
| **1. Tren / Arah** | **EMA** (20/50/200), **ADX** (kuatnya tren), *Choppiness Index* | "Pasar sedang searah kuat atau bolak-balik?" |
| **2. Momentum / Rentang** | **RSI**, **Bollinger Bands** (*BandWidth*) | "Apakah harga sudah melompat terlalu jauh atau sedang mengecil (*squeeze*)?" |
| **3. Volatilitas & Patokan** | **ATR**, **VWAP** | "Seberapa liar ayunan harga sekarang dan di mana harga wajar hari ini?" |
| **4. Derivatif Kripto** | ***Funding Rate***, ***Open Interest* (OI)**, ***Basis***, **CVD** | "Apakah mayoritas trader sedang menumpuk posisi berutang dan rawan tersapu?" |

### Temuan Riset Penting Khusus BTC Perpetual
- ***Funding* negatif ekstrem cenderung memantul**: Studi [Memon et al. (2026)](https://consensus.app/papers/details/w:22d91b9b-a211-45d1-be53-7d99f3a49b5b/?utm_source=unknown) (2019–2026) menemukan *funding* negatif di bawah persentil 10% (180 hari) diikuti rata-rata kenaikan **+0,51% dalam 24 jam**; efek ini tidak simetris pada sisi positif.
- **Sifat *mean reversion* kuat di 15 menit**: [Kitron & Wengrowicz (2026)](https://arxiv.org/abs/2608.21888) membuktikan 90% pasangan kripto di *timeframe* 15 menit cenderung berbalik arah (jauh berbeda dari saham AS yang hanya 2,7%).
- **Hati-hati *adverse selection* pada *order book***: [Albers et al. (2025)](https://arxiv.org/abs/2502.18625) mengingatkan order *limit* yang terlalu mudah terisi justru sering saat harga sedang berbalik arah.
- **Efek kelipatan 15 menit**: [Kim & Hansen (2026)](https://arxiv.org/abs/2607.09426) menemukan lonjakan volume berkala tiap pembukaan 1m/5m/15m akibat bot lain; ketidakseimbangan di menit 15 dapat memberi petunjuk arah 4–12 jam ke depan.
- **Multi-Timeframe (3 Layar)**: Pakai **4H** untuk kompas arah & cuaca pasar, **1H** untuk area *setup* & data *funding*/OI, dan **15M** untuk pelatuk *entry* (selalu tunggu *candle* selesai tutup!).

---

## 5. Tiga Cetak Biru Strategi, Router Cuaca Deterministik, & Long vs Short

Riset [Li, Laryea & Ihlamur (2026)](https://arxiv.org/abs/2604.27150) atas 900+ transaksi bot kripto menekankan bahwa **desain *exit* sama pentingnya dengan *entry***. Pastikan setiap strategi punya SL berbasis `1.5–2.5× ATR`, target R:R minimal `1.5R–2.5R`, *break-even / trailing stop*, dan *time stop* (tutup jika macet setelah 4–8 *candle* 15m/1H).

### Tiga Cetak Biru Strategi untuk Lighter

| Strategi | Kondisi Pasar | Logika Entry (*Long* / *Short* kebalikannya) | Exit & Risiko |
| --- | --- | --- | --- |
| **#1 Trend Pullback** | Tren jelas (`TRENDING`) | 4H tren naik (`EMA20 > EMA50`). Di 1H tarik balik ke EMA21/VWAP, RSI 40–60, volume naik; picu *limit* di 15m. | SL `1.5–2× ATR`, TP `2.5–3× ATR` atau *trailing stop*. |
| **#2 Mean Reversion** | Pasar datar (`RANGING`) | Di 1H–4H (atau 15m *maker* 0% fee), harga tembus batas bawah Bollinger Bands & RSI `< 30` tanpa lonjakan OI panik → cari *Long* ke garis tengah. | SL ketat `1.5× ATR`, TP di garis tengah pita, *time stop* cepat. **Mati otomatis** saat tren muncul! |
| **#3 Extreme Funding / Squeeze** | Pasar sesak (`FUNDING_EXTREME`) | Persentil *funding* 180 hari `< 10%` (negatif ekstrem) + tanda penurunan kehabisan tenaga (harga bertahan / RSI memantul) → cari *Long*. | Ambil untung bertahap dalam 4–24 jam; SL di luar ayunan ekstrem. |

### A. Cara Deterministik Bot Memilih 1 dari 3 Strategi (*State Machine* + *Hysteresis*)
**Deterministik** artinya bot memakai **aturan angka pasti (bukan tebakan AI kotak hitam)** sehingga keputusan selalu konsisten dan bisa diuji ulang. Gunakan **hanya *candle* 4H yang sudah tertutup** dengan minimal `~150` *candle* agar perhitungan ADX/EMA stabil ([Regime Detection Skill](https://skills.himanshujangir.com/skills/regime-detection-for-strategy-switching/); [VolatiCloud](https://docs.volaticloud.com/blog/market-regime-detection)).

```mermaid
flowchart TD
    B["Candle 4H Selesai Tutup (min. 150 bar)"] --> C1{"Cek 1: ATR z-score >= 2.0\natau Kekacauan Ekstrem?"}
    C1 -- "Ya" --> R0["Kandidat: HIGH_VOL_CHAOS\n(NO TRADE / Tutup Risiko)"]
    C1 -- "Tidak" --> C2{"Cek 2: Funding 180h\n< Persentil 10% atau > 90%?"}
    C2 -- "Ya" --> R3["Kandidat: FUNDING_EXTREME\n(Pilih Strategi #3)"]
    C2 -- "Tidak" --> C3{"Cek 3: ADX >= 25\n& EMA20/50/200 Searah?"}
    C3 -- "Ya" --> R1["Kandidat: TRENDING\n(Pilih Strategi #1)"]
    C3 -- "Tidak" --> C4{"Cek 4: ADX < 20\n& Chop > 61.8 atau Hurst < 0.45?"}
    C4 -- "Ya" --> R2["Kandidat: RANGING\n(Pilih Strategi #2)"]
    C4 -- "Tidak (Zona Abu 20-25)" --> HOLD["Pertahankan Status Sebelumnya"]
    R0 & R3 & R1 & R2 --> HYS{"Sama selama 3 bar\n4H berturut-turut?"}
    HYS -- "Ya" --> ACT["Ganti Strategi Aktif"]
    HYS -- "Tidak" --> HOLD
```

**Penjelasan 4 Sensor Utama (Sederhana & Terukur):**
- **Sensor Badai (`ATR z-score`)**: Mengukur apakah ayunan harga sekarang jauh di atas normal (`ATR z-score ≥ 2.0` atau `ATR > 1.5× rata-rata ATR 50`). Jika ya → prioritas tertinggi: **tahan diri / `NO TRADE`**, karena semua strategi mudah hancur saat badai.
- **Sensor Sesak (`Funding Percentile 180 hari`)**: Mengukur apakah biaya *funding* sedang berada di ujung bawah (`< 10%`) atau ujung atas (`> 90%`) dibanding 6 bulan terakhir. Jika ya → aktifkan **Strategi #3**.
- **Sensor Tren (`ADX` + arah `EMA` / kemiringan `EMA200`)**: `ADX ≥ 25` berarti tren sedang kuat (searah *bullish* jika `+DI > -DI`, *bearish* jika `-DI > +DI`). Catatan riset [Khan (2026)](https://doi.org/10.2139/ssrn.7573918): pada tren *follow*, filter sederhana `MA200` dan *Choppiness Index* sering lebih stabil daripada ADX kaku—jadi tetap wajib diuji *out-of-sample*!
- **Sensor Datar (*Choppiness Index* / *Efficiency Ratio* / *Hurst*)**:
  - ***Choppiness Index*** `> 61.8` = pasar bolak-balik di kotak sempit (`< 38.2` = tren rapi).
  - ***Kaufman Efficiency Ratio*** (rasio jarak bersih ÷ total zig-zag harga): dekat `0` = berisik/datar, dekat `1` = lurus/tren ([casoon/pine-scripts](https://github.com/casoon/pine-scripts/blob/main/indicators/trend_strength/regime_classifier/README.md)).
  - ***Hurst Exponent* (`H`)**: `H < 0.45` = cenderung membalik arah (*mean reversion*), `H > 0.55` = cenderung lanjut tren ([Grande et al., 2024](https://doi.org/10.3390/math12182911)).
- **Kunci Anti-Labil (*Hysteresis* & *Cooldown*)**:
  - Seperti AC yang menyala di 26°C dan mati di 24°C, terapkan **zona abu-abu** (`ADX 20–25` tidak boleh memicu masuk tren baru) dan wajib **konfirmasi 3 *candle* berturut-turut** (`hysteresis_bars = 3`) sebelum mengganti strategi.
  - **Penting**: *Hysteresis* **HANYA** untuk perpindahan strategi—**jangan** pakai *hysteresis* pada *Stop-Loss* atau *kill-switch* karena rem darurat wajib bekerja instan!

### B. Long & Short: Bot Terpisah atau 1 Bot dengan Strategi Dipisah?
**Rekomendasi terbaik: 1 Bot Utama (Mesin Eksekusi & Risiko Terpadu), dengan Modul Strategi & Parameter Long vs Short Dipisah!**

- **Mengapa jangan 2 bot berbeda pada 1 akun yang sama?**
  - Rawan bentrok **`nonce`** (nomor urut transaksi API Lighter per kunci) dan berebut jatah `60 req/menit`.
  - Bisa saling tabrakan posisi (satu bot buka *Long*, bot lain buka *Short* di kontrak BTC yang sama → saling menutup tanpa sengaja!).
  - Batas rugi harian, batas `max_trades_per_day`, dan *kill-switch* jadi sulit disinkronkan.
- **Mengapa ide Anda ("dipisah masuk ke tambahan strategi") tepat?**
  - Di dalam 1 mesin utama, Anda cukup memisahkan aturan menjadi **3 keluarga × 2 arah** (mis. `TrendPullback_Long`, `TrendPullback_Short`, `MeanRev_Long`, `MeanRev_Short`, `FundingSqueeze_Long`, `FundingSqueeze_Short`).
  - Keuntungannya langsung mengatasi masalah bot lama Anda (`29 LONG` vs `2 SHORT`): aturan *Short* bisa diberi konfirmasi lebih ketat (dan ukuran risiko berbeda) **tanpa merusak performa sisi *Long***.
  - **Kapan benar-benar dipisah?** Hanya jika kelak Anda ingin dua strategi memegang posisi berlawanan secara bersamaan tanpa saling mengganggu jaminan—untuk itu gunakan fitur **sub-akun Lighter** (tersedia hingga 4 sub-akun gratis di akun Standard) dengan API key terpisah.

---

## 6. Alur Pengembangan, Validasi, & Testing yang Jujur

Perlakukan ***backtest* sebagai saringan untuk membuang ide buruk, bukan bukti pasti profit masa depan** ([Bot LAB, 2026](https://dev.to/botlab/crypto-trading-bot-backtesting-7-checks-before-live-1ji8); [ML for Trading](https://ml4trading.io/third-edition/chapters/16_strategy_simulation/)).

```mermaid
flowchart TD
    S1["1. Tulis Hipotesis Sederhana (1-2 aturan jelas)"] --> S2["2. Audit Data (Mark, Index, Candle, Funding, OI)"]
    S2 --> S3["3. Backtest Jujur (T+1, Funding, Slippage, Delay 300ms)"]
    S3 --> S4["4. Anti-Contek (Holdout Buta & Walk-Forward)"]
    S4 --> S5["5. Uji Siksa (Monte Carlo dd95, Crash 2020/2022, Geser Parameter)"]
    S5 --> S6["6. Paper Trade / Testnet Lighter (min. 30 Hari)"]
    S6 --> S7["7. Live Sub-Akun Modal Mikro + Monitor 5 Guardrails"]
```

### 7 Langkah Uji Wajib
1. **Sederhana lebih tahan banting**: Riset [Putri et al. (2026)](https://consensus.app/papers/details/w:d32d6e46-9d20-4251-9ce9-bfff6e1e6722/?utm_source=unknown) membuktikan strategi BTC sederhana jauh mengungguli sistem dengan ratusan parameter saat diuji di data baru.
2. **Audit data**: Pastikan tidak ada *candle* bolong, zona waktu seragam (UTC), memakai data *perpetual* (bukan *spot*), dan ada riwayat *funding* sungguhan ([Zeng et al., 2026](https://arxiv.org/abs/2608.25348)).
3. **Biaya realistis meski fee 0%**: Tetap simulasikan *slippage* (mis. `0.02%–0.05%`), *funding* historis per jam, dan keterlambatan eksekusi—studi [AutoQuant (Deng, 2026)](https://arxiv.org/html/2512.22476v1) membuktikan menghilangkan *funding/slippage* memalsukan profit drastis.
4. **Pisah data Latih vs Uji Buta (*Walk-Forward*)**: Jangan setel parameter di seluruh 5 tahun. Latih di 2021–2023, validasi di 2024, lalu buka **uji buta** 2025–2026 **hanya sekali**, atau gunakan *Walk-Forward* bergeser tiap 6–12 bulan.
5. **Uji siksa (*Stress Test* & *Monte Carlo*)**: Acak urutan transaksi untuk mencari `dd95`, uji ulang di tahun krisis (2022), dan geser angka parameter ±10–20%—jika hasil langsung hancur, berarti itu ***overfitting*** (menghafal masa lalu).
6. ***Paper Trade* di Testnet Lighter (≥ 30 hari)**: Bandingkan hasil nyata dengan prediksi *backtest* periode yang sama. Selisih besar menandakan *bug* di kode atau asumsi eksekusi terlalu optimistis.
7. ***Live* Modal Mikro**: Mulai di sub-akun khusus dengan dana kecil, pantau rasio terisi (*fill rate*) order *maker*, *slippage* nyata, dan *funding* per minggu.

### Rapor Metrik Penting (Versi Awam)

| Metrik | Arti Sederhana | Patokan Sehat |
| --- | --- | --- |
| **CAGR** | Rata-rata persen untung per tahun jika digulung (*compounding*). | Jelas melampaui risiko dan tidak hanya 1%/tahun. |
| **Max Drawdown** | Penurunan terdalam dari puncak modal ke titik terendah. | `< 20%–30%` (kalau > 50%, psikologi hancur). |
| **Profit Factor** | Total uang menang ÷ total uang kalah. | `> 1.3 – 1.5` setelah *funding* & *slippage*. |
| **Expectancy** | Rata-rata untung/rugi bersih per transaksi (`R` atau dolar). | Wajib positif setelah seluruh beban. |
| **Sharpe / Calmar** | Mulusnya pertumbuhan dibanding guncangan / *drawdown*. | *Out-of-sample* Sharpe `> 1.0`, Calmar `> 0.8`. |
| **Jumlah Transaksi** | Total sampel (periksa keseimbangan *Long* vs *Short*). | Minimal **150–300+ trade** lintas semua cuaca. |

---

## 7. Arsitektur Teknis & Roadmap 4 Fase

### Susunan Stack Python yang Direkomendasikan
- **Riset & *Backtest***: `pandas` / `polars` + **VectorBT** (atau perluasan simulator event-driven `replay_backtest.py` Anda dengan modul *router* deterministik, *funding* per jam, *slippage*, dan *compounding* HWM).
- **Mesin Eksekusi Khusus Lighter**: 1 skrip Python `asyncio` memakai [`elliottech/lighter-python`](https://github.com/elliottech/lighter-python) (`SignerClient`, `WsClient` dengan *ping/pong* < 2 menit + *auto-reconnect*, *bounded post-only chaser*, `marginMode=1` *isolated*, dan *grouped OTOCO*).
- **Modul Guardrails & State**: Database **SQLite** (agar posisi & status *hysteresis* selamat saat mati lampu, mengacu [Morales, 2026](https://consensus.app/papers/details/w:13af4e0e-6161-4d4c-9902-96dccebc8706/?utm_source=unknown)) + notifikasi **Telegram** + rem `max_trades_per_day` & batas rugi harian `3%`.
- **Keamanan**: Simpan *API private key* di `.env`, jalankan di **sub-akun khusus bot**.

### Roadmap Eksekusi
- **Fase 1 (Minggu 1–2) — Benahi Simulator**: Naikkan `1R` dari `~0.27%` ke `0.5%–1%` dengan *HWM Ratchet + Drawdown Throttle*, tetap hitung *funding* & *slippage*, dan turunkan *timeframe* ke *day trading* menengah (15m–4H) agar sampel naik ke 150–300+ trade.
- **Fase 2 (Minggu 3–4) — Uji Router & 3 Strategi × 2 Arah**: Terapkan *state machine* deterministik (4H tutup, *hysteresis* 3 bar) untuk memilih #1/#2/#3/`NO TRADE`, dengan parameter *Long* & *Short* terpisah. Uji *Walk-Forward* + *Monte Carlo*.
- **Fase 3 (Minggu 5–8) — Integrasi Lighter Testnet**: Sambungkan *bounded post-only chaser*, paksa *isolated margin* (`3x–5x`), pasang 5 pengawas likuidasi otomatis, lalu *paper trade* ≥ 30 hari.
- **Fase 4 (Bulan 3+) — Live Modal Mikro**: Jalankan di sub-akun *mainnet* dengan dana kecil dan audit selisih *fill rate*, *slippage*, serta *funding* setiap minggu sebelum menaikkan modal.

---

## 8. Glosarium Singkat Orang Awam

| Istilah | Arti Sederhana |
| --- | --- |
| **R / Expectancy** | Satuan risiko per transaksi (`1R` = maksimal rugi jika kena *Stop-Loss*); *Expectancy* = rata-rata `R` bersih per trade. |
| **Long / Short** | *Long* = untung saat naik; *Short* = untung saat turun. |
| **Leverage & Isolated Margin** | *Leverage* = daya ungkit; *Isolated* = uang jaminan terpisah per posisi sehingga tidak menyedot saldo utama. |
| **Likuidasi (*Liquidation*)** | Penutupan paksa oleh bursa saat jaminan hampir habis. |
| **Funding Rate & Slippage** | *Funding* = biaya sewa berkala posisi *futures*; *Slippage* = selisih harga harapan vs harga nyata terisi. |
| **Maker / Post-Only / ALO** | Memasang order antre di buku pesanan (0% fee & 0 ms jeda di Lighter Standard). |
| **Immediacy & Adverse Selection** | Kerugian akibat terburu-buru hajar harga pasar atau order *limit* yang terisi tepat saat harga berbalik melawan. |
| **HWM (High-Water Mark) & Ratchet** | Puncak saldo tertinggi sepanjang masa; *ratchet* hanya menyisihkan sebagian profit saat menembus puncak baru. |
| **Drawdown Throttle** | Aturan otomatis mengecilkan ukuran risiko saat saldo sedang turun dari puncaknya. |
| **Deterministik & Hysteresis** | *Deterministik* = aturan angka pasti tanpa tebak-tebakan; *Hysteresis* = butuh beberapa konfirmasi berturut-turut agar bot tidak labil gonta-ganti strategi. |
| **Choppiness / ER / Hurst** | Tiga pengukur apakah pasar sedang bergerak lurus (tren) atau bolak-balik di tempat (datar). |
| **Overfitting & Look-Ahead Bias** | Terlalu menghafal data lama / tidak sengaja mengintip data masa depan di kode simulasi. |

---

## 9. Daftar Referensi Utama

### Dokumentasi Resmi Lighter & Teknis
- Lighter Docs — [Contract Specifications](https://docs.lighter.xyz/trading/contract-specifications) · [Trading Fees](https://docs.lighter.xyz/trading/trading-fees) · [Funding](https://docs.lighter.xyz/trading/funding) · [Order Types & Matching](https://docs.lighter.xyz/trading/order-types-and-matching) · [Rate Limits](https://docs.lighter.xyz/developers/reference/rate-limits) · [Signing Transactions](https://docs.lighter.xyz/developers/integration-guides/signing-transactions)
- Lighter Python SDK — [`elliottech/lighter-python`](https://github.com/elliottech/lighter-python) & [DeepWiki Lighter Python](https://deepwiki.com/elliottech/lighter-python/6.1-creating-and-managing-orders) (via Context7)
- [Freqtrade Documentation](https://www.freqtrade.io/en/stable/)

### Riset Akademik (Consensus & arXiv)
- [Liquidation, leverage and optimal margin in bitcoin futures markets](https://consensus.app/papers/details/w:f678c41a-a9c3-4f36-8948-7ea6a31e1f7a/?utm_source=unknown) (Cheng et al., 2021)
- [Who Loses and Why? Market Microstructure of Perpetual Futures](https://consensus.app/papers/details/w:4700e589-2433-4bb8-9b4f-3ed39c7b6bfb/?utm_source=unknown) (Jia et al., 2026)
- [The good, the bad, and latency: exploratory trading on Bybit and Binance](https://consensus.app/papers/details/w:63d05b96-6658-4d77-bcc6-783cac990c1c/?utm_source=unknown) (Albers et al., 2025)
- [Optimal trade execution in cryptocurrency markets](https://consensus.app/papers/details/w:6b53ee12-cf3d-4275-82ab-33d8cb9e5abd/?utm_source=unknown) (Bundi et al., 2024)
- [Bayesian Kelly Criterion with Parameter Uncertainty](https://consensus.app/papers/details/w:22128712-d230-4a49-9f04-c595077520d2/?utm_source=unknown) (Sukhov, 2026)
- [Optimal Stop-Loss and Take-Profit Parameterization](https://arxiv.org/abs/2604.27150) (Li, Laryea & Ihlamur, 2026)
- [Extreme Perpetual Futures Funding and Subsequent Bitcoin Returns](https://consensus.app/papers/details/w:22d91b9b-a211-45d1-be53-7d99f3a49b5b/?utm_source=unknown) (Memon et al., 2026)
- [Short-horizon mean reversion in cryptocurrency markets](https://arxiv.org/abs/2608.21888) (Kitron & Wengrowicz, 2026)
- [The Quarter-Hour Effect](https://arxiv.org/abs/2607.09426) (Kim & Hansen, 2026)
- [The Market Maker's Dilemma](https://arxiv.org/abs/2502.18625) (Albers et al., 2025)
- [Anti-Persistent Values of the Hurst Exponent in Crypto](https://doi.org/10.3390/math12182911) (Grande et al., 2024)
- [A Systematic Evaluation of Turtle Trend Following & Regime Filters](https://doi.org/10.2139/ssrn.7573918) (Khan, 2026)
- [AutoQuant: Execution-Constrained Auto-Tuning](https://arxiv.org/html/2512.22476v1) (Deng, 2026)
- [Robust Edge or Backtest Illusion? BTC Trend-Following](https://consensus.app/papers/details/w:d32d6e46-9d20-4251-9ce9-bfff6e1e6722/?utm_source=unknown) (Putri et al., 2026)
- [Point-in-Time Audit Before Alpha](https://arxiv.org/abs/2608.25348) (Zeng et al., 2026)
- [Evaluating RSI and Bollinger Bands Across Multiple Timeframes](https://consensus.app/papers/details/w:fcac3257-fb38-44eb-b8fc-af99f3a32faa/?utm_source=unknown) (Parlika et al., 2026)
- [Walk-Forward Optimized Multi-Model Ensemble](https://consensus.app/papers/details/w:13af4e0e-6161-4d4c-9902-96dccebc8706/?utm_source=unknown) (Morales, 2026)

### Panduan Praktisi & Referensi Implementasi
- [Katoshi Exchange & Chase Order Docs](https://katoshi.ai/docs/algo-script/exchange) · [Order Intent Chasing — Siebly](https://siebly.io/ai/order-intent-chaser)
- [open-broker Risk Rules](https://github.com/aurracloud/open-broker/blob/master/SKILL.md) · [bitra Capital & Margin Guards](https://bijectivelabs.github.io/bitra/opensource/capital)
- [Capital Correction / Half Compounding — Rob Carver](https://qoppac.blogspot.com/2016/06/capital-correction-pysystemtrade.html)
- [Position Sizing, CPPI & Drawdown Throttle — edgekit](https://edgekit-docs.vercel.app/tutorials/position-sizing)
- [The HWM Ratchet — 5dlibrary](https://5dlibrary.com/books/implied-volatility-skew-vertical-spreads/ratchet/)
- [Drawdown-Adjusted Sizing — T7 Wealth](https://www.t7wealth.com/risk-management-and-position-sizing) · [Scaling Rules — Algo Special](https://www.algospecial.com/guidelines/withdrawal-and-scaling.php)
- [Regime Detection For Strategy Switching — Algo-Trading-Skills](https://skills.himanshujangir.com/skills/regime-detection-for-strategy-switching/)
- [Crypto Market Regime Detection — VolatiCloud](https://docs.volaticloud.com/blog/market-regime-detection) · [casoon/pine-scripts Regime Classifier](https://github.com/casoon/pine-scripts/blob/main/indicators/trend_strength/regime_classifier/README.md)
- [How to Avoid Liquidation — Omen Blog](https://omen.trade/blog/how-to-avoid-liquidation) · [7 Checks Before Live — Bot LAB](https://dev.to/botlab/crypto-trading-bot-backtesting-7-checks-before-live-1ji8) · [Strategy Simulation — ML for Trading](https://ml4trading.io/third-edition/chapters/16_strategy_simulation/)

### Tautan Pencarian Lengkap Consensus
- [View these results in Consensus](https://consensus.app/quick/?q=optimal+execution+limit+order+post-only+adverse+selection+slippage+cryptocurrency+perpetual+futures+algorithmic+trading&utm_source=unknown)
- [View these results in Consensus](https://consensus.app/quick/?q=position+sizing+Kelly+criterion+volatility+targeting+risk+management+algorithmic+cryptocurrency+futures+trading+drawdown&utm_source=unknown)
- [View these results in Consensus](https://consensus.app/quick/?q=Bitcoin+perpetual+futures+leverage+liquidation+risk+retail+day+trading+performance&utm_source=unknown)
- [View these results in Consensus](https://consensus.app/quick/?q=Bitcoin+perpetual+futures+funding+rate+open+interest+order+book+imbalance+predictive+signal+algorithmic+trading&utm_source=unknown)
- [View these results in Consensus](https://consensus.app/quick/?q=cryptocurrency+algorithmic+trading+technical+indicators+trend+following+mean+reversion+regime+switching+BTC+performance&utm_source=unknown)

Upgrade to Consensus Pro to include more data like study design and key takeaways for every result.: https://consensus.app/pricing/?utm_source=unknown
