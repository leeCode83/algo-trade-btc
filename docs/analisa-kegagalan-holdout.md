# Analisa: Kenapa Bot Gagal di Data Ujian (*Holdout*)?

Tanggal: 2026-12-22. Konfigurasi yang dianalisa: `trial-039` / `trial-040` (Long+Short, TP `1.5R`, risiko `3%`).

## Jawaban singkat

**Penyebab utamanya adalah keunggulan strategi yang terlalu tipis, dan cara uji kita membuatnya tampak lebih kuat dari aslinya.** Manajemen risiko bukan penyebab kegagalan, tetapi risiko `3%` memperbesar kerusakannya. Kurangnya informasi mungkin ikut berperan, tetapi belum terbukti.

| Dugaan | Putusan | Bukti utama |
| :--- | :--- | :--- |
| Strategi kurang kuat | **Ya, penyebab utama** | Sinyal masuk tidak terbukti lebih baik dari masuk acak di tren yang sama |
| Cara uji terlalu optimis | **Ya, penyebab utama** | Hasil turun dari `+0.127R` menjadi sekitar `+0.08R` per transaksi saat diuji lebih jujur |
| Kondisi pasar berubah | **Ikut berperan** | Harga BTC turun `46%` selama Holdout, posisi Long rugi `-6.41R` |
| Manajemen risiko buruk | **Bukan penyebab, tetapi memperparah** | `trial-014` memakai risiko `0.5%` dan tetap gagal |
| Kurang informasi | **Mungkin, belum terbukti** | Bot hampir hanya membaca harga; data *open interest* tersedia tetapi tidak dipakai |
| Biaya dan slippage | **Bukan penyebab utama** | Sebelum biaya pun hasil Holdout hanya `+1.38R` |

**Istilah:** `1R` = uang yang siap hilang dalam satu transaksi (sekarang `3%` modal, sekitar `3 USDC` dari `100 USDC`). *Riset* = `80%` data lama untuk merancang. *Holdout* = `20%` data terakhir untuk ujian.

## Temuan

### 1. Sinyal masuk belum terbukti punya keahlian

Saya membandingkan sinyal *1H Pullback* dengan masuk pada jam acak, di tren 4 jam yang sama dan dengan aturan keluar yang sama (data Riset, `1.500` simulasi).

| Arah | Sinyal bot | Masuk acak | Peluang acak menyamai atau mengalahkan bot |
| :--- | :--- | :--- | :--- |
| Long | `+0.108R` | `+0.075R` | `22%` |
| Short | `+0.037R` | `0.000R` | `26%` |

- Agar dianggap meyakinkan, angka terakhir biasanya harus di bawah `5%`.
- Artinya, sebagian besar untung Long datang dari **ikut tren naik**, bukan dari ketepatan waktu masuk.
- Modul *4H Breakout* lebih baik (`+0.181R`, `199` transaksi), tetapi belum saya bandingkan dengan masuk acak.
- Short hampir tidak menghasilkan di Riset: `+2.8R` dari `150` transaksi selama 5 tahun.

### 2. Cara uji "Walk-Forward" kita terlalu optimis

*Walk-Forward* seharusnya memilih pengaturan dari data lama, lalu mengujinya di data berikutnya. Kode kita (`evaluate_mtf_walk_forward`) memakai **satu pengaturan tetap** dan hanya memotong hasilnya per periode. Pengaturan itu sudah dipilih setelah melihat seluruh data Riset, jadi bagian "validasi"-nya bukan ujian yang benar-benar baru.

Saya mengulanginya dengan benar memakai `40` kombinasi pengaturan di data Riset:

| Cara uji | Rata-rata per transaksi | Profit Factor |
| :--- | :--- | :--- |
| Laporan lama, bagian validasi (`trial-039`) | `+0.115R` | `1.33` |
| Pilih ulang di setiap periode: hasil saat latihan | `+0.187R` | `1.55` |
| Pilih ulang di setiap periode: **hasil saat ujian** | **`+0.076R`** | **`1.20`** |

- Hasil ujian yang jujur kurang dari separuh hasil latihannya. Ini tanda *overfitting*: pengaturan terlalu cocok dengan masa lalu.
- Angka `+0.076R` juga belum meyakinkan secara statistik (nilai *t* `1.27`, biasanya dicari `2` atau lebih).
- Gerbang Riset lama jadi terlalu mudah dilewati. Ke-`40` kombinasi semuanya untung di Riset, sehingga "untung di Riset" tidak banyak membuktikan apa-apa.

### 3. Pasar Holdout berbalik arah

- Selama Riset, BTC naik dari sekitar `11.700` ke `110.000`. Selama Holdout, BTC **turun dari `110.674` ke `59.587` (`-46%`)**.
- Tren naik ada di `27%` waktu Holdout, sedangkan di 2023–2024 sekitar `50%`.
- Long rugi `-6.41R` (`trial-038`). Dengan Short ditambahkan, hasilnya menjadi `-0.26R` (`trial-040`), jadi Short menyumbang sekitar `+6.15R`.
- Ini bukan alasan penuh. Pada pasar turun tahun 2022, Long masih untung `+5.0R`, jadi keunggulannya memang tidak stabil.
- Untung Riset juga menumpuk: tahun 2024 menyumbang `37.6%` dari total, dan hanya `57%` bulan yang positif.

### 4. Risiko 3% terlalu besar untuk keunggulan setipis ini

- Mengecilkan risiko tidak mengubah strategi rugi menjadi untung. Buktinya `trial-014`, dengan risiko `0.5%`, juga gagal.
- Namun, risiko menentukan sakitnya. Penurunan modal Holdout sebesar `34.26%` akan menjadi sekitar `11%` pada risiko `1%`.
- Uji Monte Carlo juga sudah gagal pada risiko `3%` (`35.62%`, batas `30%`).
- Risiko `1%` masih bisa dijalankan dengan `100 USDC`. Ukuran posisi biasanya sekitar `39 USDC`, di atas minimum Lighter `10 USDC`.

### 5. Ini belum *day trading*

- Rata-rata posisi ditahan `25` jam, dan `53%` ditahan lebih dari sehari.
- Bot hanya membuka sekitar `2` transaksi per minggu.
- Memaksa bot keluar lebih cepat tidak menyelesaikannya (data Riset):

| Batas waktu tahan | Rata-rata per transaksi | Profit Factor |
| :--- | :--- | :--- |
| Sekarang (`32`/`48` jam) | `+0.127R` | `1.36` |
| `12` jam | `+0.032R` | `1.13` |
| `8` jam | `+0.028R` | `1.13` |
| `4` jam, SL lebih dekat | `+0.002R` | `1.00` |

Strategi ini hidup dari tren beberapa hari. Untuk *day trading*, bot perlu **sumber sinyal yang berbeda**, bukan versi cepat dari strategi sekarang.

### 6. Informasi yang dibaca bot sempit

- Hampir semua sensor (EMA, ADX, ATR, RSI, Donchian) adalah olahan harga yang sama. Volume dan *funding* hanya dipakai sebagai saringan.
- Data *open interest* (jumlah kontrak terbuka) sudah diunduh, tetapi tidak dipakai strategi. Data buku order dan likuidasi belum ada.
- Menambah data **belum tentu** membantu. Setiap data baru harus terbukti lebih baik dari masuk acak.

### 7. Ujiannya sendiri punya kelemahan

- **Syarat *Win Rate* `>= 50%` tidak cocok dengan TP `1.5R`.** *Win Rate* di Riset saja hanya `46.95%`. Seandainya keunggulan Riset nyata, peluang lolos semua syarat hanya sekitar `24%`; tanpa syarat ini sekitar `72%`.
- **Datanya sedikit.** Untuk membuktikan keunggulan `+0.08R` perlu sekitar `600` transaksi, atau hampir `6` tahun dengan frekuensi sekarang. Holdout hanya berisi `129`.
- Jadi, Holdout tidak membuktikan strategi pasti rugi. Namun hasil Profit Factor `0.995` juga jelas tidak layak diberi uang asli.
- **Celah kecil di simulator:** SL tidak diperiksa pada candle 1 jam saat posisi dibuka. Ini menyentuh `5` dari `509` transaksi, sekitar `2R`. Perlu diperbaiki, tetapi bukan penyebab kegagalan.

## Harapan realistis untuk 100 USDC

Jika keunggulan `+0.08R` memang nyata, dengan sekitar `100` transaksi per tahun dan risiko `1%`, hasilnya kira-kira **`8 USDC` per tahun**. Angka ini belum terbukti dan bisa juga nol atau rugi.

## Rekomendasi (berurutan)

1. **Jangan pakai uang asli dulu**, dan berhenti menyetel TP, SL, atau EMA pada strategi ini.
2. **Perbaiki alat ujinya:** *Walk-Forward* yang memilih ulang pengaturan, pembanding masuk acak sebagai syarat wajib, SL pada candle masuk, dan syarat *Win Rate* yang sesuai dengan TP.
3. **Turunkan risiko ke `0.5%–1%`** sampai ada bukti keunggulan.
4. **Rancang sinyal khusus *day trading*** (tahan di bawah `8` jam, lebih sering) dari ide yang jelas, misalnya *open interest* dengan *funding*. Buang cepat jika tidak mengalahkan masuk acak.
5. **Uji akhir memakai data baru** setelah 30 November 2026 atau *paper trading*. Holdout lama sudah dipakai `4` kali dan tidak lagi netral.

## Cara analisa ini dibuat

- Semua simulasi hanya memakai data Riset `80%`, dicatat sebagai `trial-041` di `experiments/log.jsonl`.
- Angka hasil Holdout diambil dari log lama. **Strategi tidak dijalankan ulang di Holdout.** Data Holdout hanya dibaca untuk menggambarkan pasar (harga dan porsi tren).
- Uji masuk acak memakai simulasi terpisah yang lebih sederhana (tanpa syarat order *limit* terisi), sehingga angkanya sedikit berbeda dari mesin utama.
