/**
  ******************************************************************************
  * @file    codecs.c
  * @brief   mu-law, Opus and Codec2 behind one interface.
  *
  * The settings match step 1 of the comparison (software/statlink/codec_air.py):
  * 8 kHz mono, one codec frame per radio packet, constant bitrate. Opus also runs
  * at variable bitrate (VBR): to fill a constant packet exactly, its encoder
  * repeats the quantisation up to 6 times per frame, and with VBR it doesn't.
  *
  * All codec state comes from one static arena that is emptied on every open,
  * so its peak fill level is the state's exact size and nothing uses the C heap.
  ******************************************************************************
  */

#include "codecs.h"
#include "audio_codec.h"
#include <string.h>

#if BENCH_OPUS
#include "opus.h"
#endif
#if BENCH_C2_3200 || BENCH_C2_2400 || BENCH_C2_1300 || BENCH_C2_700C
#define BENCH_C2 1
#include "codec2.h"
#include "arm_math.h"
#include <stdio.h>
#include <stdlib.h>
#endif

uint32_t codec_state_enc;
uint32_t codec_state_dec;
uint32_t codec_errors;

/* ---- State arena --------------------------------------------------------- */

#if BENCH_OPUS || BENCH_C2
static uint8_t  arena[56U * 1024U] __attribute__((aligned(8)));
static uint32_t arena_used;

static void *arena_take(size_t size)
{
  size = (size + 7U) & ~(size_t)7U;
  if (size > (sizeof(arena) - arena_used)) { Bench_Panic("arena full"); }

  void *p = &arena[arena_used];
  arena_used += size;
  memset(p, 0, size);
  return p;
}
#endif

/* ==========================================================================
   mu-law: the shipping codec, firmware/master/Core/Src/audio_codec.c
   ==========================================================================
   "full" is the firmware's whole frame: FIR and decimation from 16 kHz, 300 Hz
   high-pass, companding. Its time must agree with audio.encode/audio.decode in
   the measured runs, which checks this bench against the real firmware.

   "companding" is only the codec. Full minus companding is the filtering, which
   any other codec would need in front of it as well. */

static uint16_t adc[2U * 80U];
static uint16_t dac[2U * 80U];

static void ulaw_open(const codec_case_t *c) { (void)c; }

static void ulaw_before(const int16_t *pcm)
{
  for (uint32_t i = 0U; i < 160U; i++)
  {
    adc[i] = (uint16_t)((pcm[i / 2U] >> 4) + 2048);
  }
}

static uint32_t ulaw_full_encode(const int16_t *pcm, uint8_t *packet)
{
  (void)pcm;
  AudioCodec_EncodeFrame(adc, 160U, packet, 80U);
  return 80U;
}

static void ulaw_full_decode(const uint8_t *packet, uint32_t len, int16_t *pcm)
{
  (void)pcm; (void)len;
  AudioCodec_DecodeFrame(packet, 80U, dac, 160U);
}

static void ulaw_after(int16_t *pcm)
{
  for (uint32_t i = 0U; i < 80U; i++)
  {
    pcm[i] = (int16_t)(((int32_t)dac[2U * i] - 2048) * 16);
  }
}

static uint32_t ulaw_encode(const int16_t *pcm, uint8_t *packet)
{
  for (uint32_t i = 0U; i < 80U; i++) { packet[i] = AudioCodec_MuLawEncode(pcm[i]); }
  return 80U;
}

static void ulaw_decode(const uint8_t *packet, uint32_t len, int16_t *pcm)
{
  (void)len;
  for (uint32_t i = 0U; i < 80U; i++) { pcm[i] = AudioCodec_MuLawDecode(packet[i]); }
}

/* ==========================================================================
   Opus: arg = bitrate, application, complexity, VBR
   ========================================================================== */

#if BENCH_OPUS

static OpusEncoder *enc;
static OpusDecoder *dec;
static uint16_t     opus_frame;
static uint16_t     opus_packet;      /* exact size, or 0 for VBR */
static uint16_t     opus_cap;

/* Opus calls this instead of fprintf + abort (OVERRIDE_celt_fatal). */
void celt_fatal(const char *str, const char *file, int line)
{
  (void)file; (void)line;
  Bench_Panic(str);
}

static void check(bool ok) { if (!ok) { codec_errors++; } }

static void opus_open(const codec_case_t *c)
{
  arena_used = 0U;
  enc = arena_take((size_t)opus_encoder_get_size(1));
  codec_state_enc = arena_used;
  dec = arena_take((size_t)opus_decoder_get_size(1));
  codec_state_dec = arena_used - codec_state_enc;
  opus_frame  = c->frame;
  opus_packet = (c->arg[3] != 0) ? 0U : c->packet;
  opus_cap    = (c->arg[3] != 0) ? c->packet : MAX_PACKET;

  check(opus_encoder_init(enc, 8000, 1, (int)c->arg[1]) == OPUS_OK);
  check(opus_encoder_ctl(enc, OPUS_SET_BITRATE(c->arg[0])) == OPUS_OK);
  check(opus_encoder_ctl(enc, OPUS_SET_VBR(c->arg[3])) == OPUS_OK);
  check(opus_encoder_ctl(enc, OPUS_SET_COMPLEXITY(c->arg[2])) == OPUS_OK);
  check(opus_decoder_init(dec, 8000, 1) == OPUS_OK);
}

static uint32_t opus_enc_frame(const int16_t *pcm, uint8_t *packet)
{
  const int len = opus_encode(enc, pcm, opus_frame, packet, opus_cap);
  check((len > 0) && ((opus_packet == 0U) || (len == opus_packet)));
  return (len > 0) ? (uint32_t)len : 0U;
}

static void opus_dec_frame(const uint8_t *packet, uint32_t len, int16_t *pcm)
{
  check(opus_decode(dec, packet, (packet != NULL) ? (int)len : 0,
                    pcm, opus_frame, 0) == opus_frame);
}

/* Lost packets only cost decoder time, so one case per setting runs them. */
#define OPUS(label, ms, bytes, rate, app, cplx, vbr, dump_)                     \
  { "opus " label " c" #cplx, (ms) * 8U, (bytes), (dump_), ((cplx) == 0),       \
    opus_open, opus_enc_frame, opus_dec_frame, NULL, NULL,                      \
    { (rate), (app), (cplx), (vbr) } }
#define CBR 0
#define VBR 1
#define VOIP      OPUS_APPLICATION_VOIP
#define LOWDELAY  OPUS_APPLICATION_RESTRICTED_LOWDELAY

#endif /* BENCH_OPUS */

/* ==========================================================================
   Codec2: arg = mode
   ========================================================================== */

#if BENCH_C2

static struct CODEC2 *c2;
static uint32_t       c2_packet;

/* Codec2 allocates its state on create and, in mode 700C, also some scratch in
   every frame. Scratch is given back in one go once all of it has been freed;
   the peak counts towards the state, because an integration needs that RAM. */
static bool     c2_opened;
static uint32_t c2_state;       /* arena level after create */
static uint32_t c2_scratch;     /* scratch blocks not freed yet */

void *codec2_malloc(size_t size)
{
  void *p = arena_take(size);
  if (c2_opened) { c2_scratch++; }
  if (arena_used > codec_state_enc) { codec_state_enc = arena_used; }
  return p;
}

void *codec2_calloc(size_t n, size_t size) { return codec2_malloc(n * size); }

void codec2_free(void *ptr)
{
  if (!c2_opened || (ptr == NULL)) { return; }
  if (c2_scratch == 0U) { Bench_Panic("codec2 free"); }
  if (--c2_scratch == 0U) { arena_used = c2_state; }
}

/* See CMakeLists.txt: only the length Codec2 uses. */
arm_status arm_rfft_fast_init_f32(arm_rfft_fast_instance_f32 *S, uint16_t n)
{
  if (n != 512U) { Bench_Panic("rfft length"); }
  return arm_rfft_fast_init_512_f32(S);
}

/* Reachable only through Codec2's debug files, which are never open. Own stubs,
   so that the C library's stdio does not count as part of the codec. */
size_t fwrite(const void *p, size_t size, size_t n, FILE *f)
{
  (void)p; (void)size; (void)n; (void)f;
  Bench_Panic("fwrite");
  return 0U;
}
void abort(void) { Bench_Panic("abort"); for (;;) { } }

static void c2_open(const codec_case_t *c)
{
  arena_used = 0U;
  c2_opened  = false;
  c2_scratch = 0U;
  c2 = codec2_create((int)c->arg[0]);     /* one state for both directions */
  if (c2 == NULL) { Bench_Panic("codec2_create"); }
  c2_packet = c->packet;
  c2_state  = arena_used;
  c2_opened = true;
  if ((codec2_samples_per_frame(c2) != c->frame) ||
      (codec2_bytes_per_frame(c2) != c->packet)) { codec_errors++; }
}

static uint32_t c2_encode(const int16_t *pcm, uint8_t *packet)
{
  codec2_encode(c2, packet, (short *)pcm);
  return c2_packet;
}

static void c2_decode(const uint8_t *packet, uint32_t len, int16_t *pcm)
{
  (void)len;
  codec2_decode(c2, pcm, packet);
}

#define C2(label, ms, bytes, mode)                                              \
  { "codec2 " label, (ms) * 8U, (bytes), true, false, c2_open,                         \
    c2_encode, c2_decode, NULL, NULL, { (mode) } }

#endif /* BENCH_C2 */

/* ========================================================================== */

const codec_case_t codec_cases[] =
{
  { "mulaw full",       80U, 80U, true,  false, ulaw_open, ulaw_full_encode,
    ulaw_full_decode, ulaw_before, ulaw_after, { 0 } },
  { "mulaw companding", 80U, 80U, false, false, ulaw_open, ulaw_encode, ulaw_decode,
    NULL, NULL, { 0 } },

#if BENCH_OPUS
  /* The main candidate. At 8 kHz Opus's complexities 4-5, 6-7 and 8-10 are the
     same settings (silk/control_codec.c): identical packets. */
  OPUS("16k 20ms", 20U, 40U, 16000, VOIP, 0, CBR, true),
  OPUS("16k 20ms", 20U, 40U, 16000, VOIP, 1, CBR, false),
  OPUS("16k 20ms", 20U, 40U, 16000, VOIP, 2, CBR, false),
  OPUS("16k 20ms", 20U, 40U, 16000, VOIP, 5, CBR, true),
  OPUS("16k 20ms", 20U, 40U, 16000, VOIP, 8, CBR, false),
  /* The same at variable bitrate, at most one packet of today's size. */
  OPUS("16k 20ms vbr", 20U, 80U, 16000, VOIP, 0, VBR, true),
  OPUS("16k 20ms vbr", 20U, 80U, 16000, VOIP, 1, VBR, false),
  OPUS("16k 20ms vbr", 20U, 80U, 16000, VOIP, 2, VBR, true),
  OPUS("16k 20ms vbr", 20U, 80U, 16000, VOIP, 5, VBR, true),
  OPUS("16k 20ms vbr", 20U, 80U, 16000, VOIP, 8, VBR, false),
  OPUS("16k 10ms vbr", 10U, 80U, 16000, VOIP, 0, VBR, true),
  OPUS("16k 10ms vbr", 10U, 80U, 16000, VOIP, 5, VBR, false),
  /* The other step 1 settings. */
  OPUS("16k 10ms", 10U, 20U, 16000, VOIP, 0, CBR, true),
  OPUS("16k 10ms", 10U, 20U, 16000, VOIP, 5, CBR, false),
  OPUS("12k 20ms", 20U, 30U, 12000, VOIP, 0, CBR, true),
  OPUS("12k 20ms", 20U, 30U, 12000, VOIP, 5, CBR, false),
  OPUS("24k 20ms", 20U, 60U, 24000, VOIP, 0, CBR, true),
  OPUS("24k 20ms", 20U, 60U, 24000, VOIP, 5, CBR, false),
  OPUS("32k 10ms lowdelay", 10U, 40U, 32000, LOWDELAY, 0, CBR, true),
  OPUS("32k 10ms lowdelay", 10U, 40U, 32000, LOWDELAY, 5, CBR, false),
#endif

#if BENCH_C2_3200
  C2("3200", 20U, 8U, CODEC2_MODE_3200),
#endif
#if BENCH_C2_2400
  C2("2400", 20U, 6U, CODEC2_MODE_2400),
#endif
#if BENCH_C2_1300
  C2("1300", 40U, 7U, CODEC2_MODE_1300),
#endif
#if BENCH_C2_700C
  C2("700C", 40U, 4U, CODEC2_MODE_700C),
#endif
};

const uint32_t codec_case_count = sizeof(codec_cases) / sizeof(codec_cases[0]);
