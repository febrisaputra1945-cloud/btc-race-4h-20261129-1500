# BTC Scalp Race 4H — Mean-Reversion Grid Scalper

Entri untuk kompetisi Make.fun `btc-race-4h-20261129-1500`
("BTC scalp race on 1-minute bars", hadiah total $100, top-50 dibayar).
Bot Python 3.13, stdlib saja + SDK kit yang di-vendor, tanpa network,
tanpa wall clock, tanpa random, deterministik.

## Strategi

**Anchor grid mean-reversion, slice $100.** Level harga tetap (log-spaced)
setiap 15 bps dari close pertama (`P0 * 1,0015^k`). Saat close jatuh ke
level yang masih bebas, bot membeli satu slice $100 di sana; tiap slice
dijual utuh saat close naik 15 bps di atas harga fill-nya sendiri. Maksimal
posisi $1.000 (10 slice), satu slice per level, maksimal satu buy per bar.
Tidak ada buy baru setelah bar 1.425; semua slice diratakan mulai bar 1.435
(harness meratakan sisanya di close terakhir).

Kenapa grid: jendela dev 24 jam itu range-bound (return 1-menit std 5,66 bps,
~30% bar flat, harga $59.278 → $59.900, +1,04%), sementara satu round-trip
berbiaya ~15 bps pada ukuran $100 (fee 4 bps + slippage 2 bps + price impact
~1,6 bps per sisi). Sinyal harus mengalahkan biaya itu — dan riset offline
menunjukkan hanya grid yang berhasil (lihat "Yang sudah diuji dan kalah").

**Yang TIDAK dilakukan bot ini — keputusan desain yang disengaja:**

- **Bukan jadwal DP.** Top-10 leaderboard dev semuanya $59,80 persis dengan
  236–238 trade — itu ceiling optimal DP atas jendela dev yang frozen dan
  dipublikasikan. Jadwal itu hindsight: tidak bisa terulang di race window
  4 jam yang belum terlihat siapa pun. Bot ini tidak meng-hardcode jadwal
  dev dan tidak mendeteksi dev-window untuk mode-switch. Setiap keputusan
  di sini kausal, hanya memakai bar yang sudah tertutup.
- **Bukan mean-reversion z-score/Bollinger polos, bukan momentum.** Keduanya
  diukur dan kalah (lihat bawah).
- **Gate Donchian tersedia tapi OFF secara default.** Jangan beli saat close
  adalah low 20-bar terbaru. Diukur netral di dev (PnL +$6,36 vs +$6,52,
  trade 114 vs 120) — race butuh setiap trade, jadi gate dimatikan. Nyalakan
  dengan `"donchian_on": True` di `PARAMS` bila menginginkan perlindungan
  dari buying-the-dip yang jatuh terus.

## Parameter

| Parameter | Nilai | Alasan |
|---|---|---|
| `step_bps` | 15 | Jarak antar level grid. 10 terlalu rapat (biaya memakan profit), 20–25 terlalu jarang (trade <120). |
| `tp_bps` | 15 | Take-profit per slice. TP 20 untung sedikit lebih besar (+$7,46) tapi hanya 100 trade — di bawah target 120. |
| `slice_usdc` | 100 | Minimum buy yang dihitung race ($100). Lebih kecil dilarang; lebih besar menaikkan impact per trade. |
| `max_pos_usdc` | 1000 | 10 slice. Cap lebih kecil memperparah macet di segmen sepi (diukur). |
| `max_buys_per_bar` | 1 | Disiplin: satu level per bar. |
| `donchian_on` / `donchian_lookback` | False / 20 | Gate arah (lihat atas). |
| `end_no_buy_seq` / `end_flat_seq` | 1425 / 1435 | Endgame jendela 1.440 bar. |
| `max_slip_bps` | 100 | 1%: fill yang meleset >1% dari close keputusan ditolak, bukan dikejar. |

## Hasil jendela dev (harness replay lokal `muse_worker/bars-replay.js`)

Dua run, action log byte-identik (`d4414480…e201`, 68.228 byte). Angka di bawah
dari harness; simulator float offline memberi angka yang dekat (+$7,64) dan
dipakai hanya untuk Sharpe segmen-segmen yang tidak diekspos harness.

| Metrik | Nilai | Target / batas |
|---|---|---|
| Net PnL dev | **+$6,52** | > $0 (dev gate) ✓ |
| Trade (filled orders) | **120** | ≥ 120 (ekspektasi ≥20 di 240 bar race) ✓ |
| Max drawdown | **1,72%** | ≤ 25% (batas keras) ✓ |
| Return | +0,65% | — |
| Fee total (4 bps) | $4,80 | — |
| Sharpe per-bar | +0,0102 | positif ✓ |
| Net PnL pada 2x fee+slippage | **+$0,15** | positif, tipis — lihat Risiko |
| Rejected orders | 0 | — |
| Determinisme | identik 2 run | wajib ✓ |

### Per segmen 4 jam (satu run penuh, equity marks harness)

| Segmen | dPnL | Trade | Max DD segmen |
|---|---|---|---|
| 0 (bar 0–239) | −$0,35 | 33 | 0,30% |
| 1 (240–479) | −$0,57 | 5 | 0,33% |
| 2 (480–719) | −$0,38 | 5 | 0,35% |
| 3 (720–959) | +$1,31 | 6 | 0,17% |
| 4 (960–1199) | −$13,01 | 13 | 1,72% |
| 5 (1200–1439) | +$19,52 | 58 | 0,79% |
| **Total** | **+$6,52** | **120** | **1,72%** |

Bacaan jujur: hampir seluruh profit berasal dari segmen 5 (rally +2,22%),
sementara segmen 4 (jatuh −1,57%) merugikan −$13,01. Grid mengakumulasi
posisi penuh saat harga jatuh lalu menjualnya saat harga pulih. Di segmen
sepi (1–3) grid hampir tidak berdagang (5–6 trade per 240 bar).

### Sensitivitas parameter (harness asli, varian tetangga)

| Varian | PnL | Trade | Max DD |
|---|---|---|---|
| step 12 / tp 15 | +$5,78 | 118 | 1,83% |
| step 15 / tp 12 | +$6,07 | 124 | 1,75% |
| **step 15 / tp 15 (dipilih)** | **+$6,52** | **120** | **1,72%** |
| step 15 / tp 20 | +$7,46 | 100 | 1,73% |
| step 20 / tp 15 | +$6,33 | 122 | 1,59% |
| step 10 / tp 15 | +$5,50 | 130 | 1,93% |
| step 15 / tp 15 + Donchian 20 | +$6,36 | 114 | 1,69% |

Semua tetangga positif — titik pilihan stabil, bukan puncak sempit hasil
overfit. TP 20 lebih untung tapi gagal target trade; TP 12/10 menambah trade
dengan PnL sedikit lebih rendah.

### Perbandingan dengan 6 baseline kit (harness yang sama)

| Baseline | PnL dev | Trade | Max DD |
|---|---|---|---|
| adx-momentum | −$43,26 | 31 | 5,96% |
| buy-and-hold | +$6,39 | 1 | 2,27% |
| ema-cross | −$91,37 | 55 | 9,25% |
| hold-cash | $0,00 | 0 | 0,00% |
| momentum | +$6,06 | 1 | 2,27% |
| rsi-bollinger | −$41,12 | 20 | 5,23% |
| **grid ini** | **+$6,52** | **120** | **1,72%** |

Grid mengalahkan buy-and-hold tipis di PnL (+$6,52 vs +$6,39) dengan 120
trade (vs 1) dan DD lebih kecil — dan buy-and-hold gagal syarat 20 trade
race, sementara grid memenuhinya di dev.

## Yang sudah diuji dan kalah (simulator offline, model fill yang sama)

Semua angka PnL dev dari simulator float (bukan harness), untuk perbandingan
antar-desain saja:

- **Mean-reversion Bollinger/z-score** (beli z<−1,0/−1,2, TP 25/SL 30,
  hold 30, $300): −$10 s.d. −$36, 28–92 trade. Asimetri TP/SL vs biaya
  ~21 bps/round-trip menghancurkan ekspektasi; setelah dip, median
  kenaikan 20 bar hanya +1,8 bps (P > 40 bps cuma 2%).
- **Momentum 1-bar jump** (beli setelah bar ≥+10 bps, TP/SL ketat):
  −$3 s.d. −$9, 24–30 trade. Ekspektasi kondisional memang momentum
  (+15–19 bps pasca bar +10), tapi TP/SL + lag fill 1 bar memakannya.
- **Donchian breakout** (beli high baru 10–120 bar): −$6 s.d. −$9,
  24–31 trade.
- **Grid ref bergerak** (beli tiap −step dari trade terakhir): +$3,58,
  42 trade — positif tapi terlalu jarang.
- **Split exit** ($200 slice, jual $100 di TP1 lalu $100 di TP2):
  +$6–9, 66–78 trade — lebih sedikit trade karena slice lebih besar.
- **Level re-use** (2–3 slice per level): trade menumpuk di segmen 0 lalu
  macet total di segmen 1–4 (0 trade) — lebih buruk.
- **Time exit** (jual paksa setelah 30–120 bar): −$11 s.d. −$43 —
  bencana; slice dijual rugi.
- **Trailing stop** per slice (8–20 bps): −$24 s.d. −$59 — churn rugi.
- **TP/step adaptif ATR**: PnL +$4–6, PnL 2x-fees negatif — lebih buruk
  dari grid tetap.
- **DP optimum (diagnostik, bukan strategi)**: all-in/all-out ukuran penuh
  +$41,25 (5 trip); ukuran $100 +$7,68 (30 trip). Menegaskan: profit
  hindsight ada, tapi tidak ada sinyal kausal yang menangkapnya dengan
  andal — itulah kenapa leaderboard $59,80 tidak bisa ditiru secara jujur.

## Risiko dan batas — dibaca sebelum submit

1. **Syarat 20 trade race berisiko di window sepi.** Dev memberi 120 trade
   / 1.440 bar (rata-rata 20 per 240 bar), tapi per segmen bervariasi
   5–58. Bila race window seperti segmen 1–3 (sepi, 5–6 trade), entri ini
   gagal guardrail dan tidak mendapat hadiah meski PnL positif.
2. **Margin 2x-fees sangat tipis (+$0,15).** Bila fee/slippage efektif di
   grader sedikit lebih tinggi dari model, PnL 2x-fees bisa negatif
   (tidak menggagalkan gate — gate hanya memakai PnL 1x — tapi
   menunjukkan edge yang rapuh).
3. **Profit terkonsentrasi.** Satu segmen rally (+$19,52) menutupi satu
   segmen jatuh (−$13,01). Bila race window jatuh tanpa pulih dalam 4 jam,
   grid berakhir dengan posisi penuh yang merugi (maksimal terpapar
   $1.000, DD dev 1,72% — jauh di bawah batas 25%, tapi PnL race bisa
   negatif dan tetap dibayar bila masuk top-50 sesuai aturan).
4. **Tidak ada perlindungan tren.** Grid membeli setiap penurunan level
   tanpa memandang arah pasar (gate Donchian OFF). Di downtrend panjang
   ia mengakumulasi sampai penuh lalu menunggu.
5. **Dev gate lolos dengan margin kecil.** +$6,52 dari $1.000 (0,65%).
   Angka resmi grader bisa bergeser sedikit karena aritmetika integer;
   margin cukup, tapi bukan kemenangan telak.
6. **Race window tidak terlihat.** Semua angka di atas adalah dev window.
   Peringkat final ditentukan race window 240 bar yang unseen — tidak ada
   klaim apa pun tentang hasilnya.

## File

- `main.py` — entrypoint (bot grid; protokol via `makefun_bars.run`).
- `vendor/makefun_bars.py` — SDK kit, byte-identik (sha256
  `80452b00d2eb1e9c959e73d41cda6ca726cdbe7bfa4065d48278c22eccd276ff`).
- `tests/test_bot.py` — 26 unit test (protokol, determinisme 2 run
  byte-identik, fill/reject, sizing $100, cap posisi, endgame, gate
  Donchian, larangan network/clock/random).
- `README.md` — dokumen ini.
- `LICENSE` — MIT.

## Menjalankan tes

```sh
python3 -m unittest discover -s tests -v
```

## Menjalankan replay lokal

```sh
node muse_worker/bars-replay-cli.js work/btc-race-4h-20261129-1500 main.py \
  btc-race-4h-20261129-1500-kit
```

(Grade resmi memakai `node cli/makefun.mjs grade-local --kit . --bot <repo>
--driver docker`, yang butuh Docker/Python 3.13 — tidak tersedia di VM ini,
jadi dipakai harness replay lokal yang kodenya di-port dari kontrak kit.)
