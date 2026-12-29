/**
  ******************************************************************************
  * @file    codecs.h
  * @brief   The codecs under test, behind one interface. See codecs.c.
  ******************************************************************************
  */

#ifndef CODECS_H
#define CODECS_H

#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>

#define MAX_FRAME   320U        /* samples: 40 ms at 8 kHz                     */
#define MAX_PACKET  80U         /* bytes: mu-law 10 ms                         */

typedef struct codec_case codec_case_t;

struct codec_case
{
  const char *name;
  uint16_t    frame;            /* samples per frame, 8 kHz                    */
  uint16_t    packet;           /* bytes per frame on the air                  */
  bool        dump;             /* also send packets and decoded audio         */

  void (*open)(const codec_case_t *c);        /* fresh encoder and decoder     */
  void (*encode)(const int16_t *pcm, uint8_t *packet);             /* timed    */
  void (*decode)(const uint8_t *packet, int16_t *pcm);             /* timed    */

  /* Untimed, optional: anything around the codec that is not its cost. */
  void (*before)(const int16_t *pcm);         /* before encode                 */
  void (*after)(int16_t *pcm);                /* after decode                  */

  int32_t arg[3];               /* per codec: see codecs.c                     */
};

extern const codec_case_t codec_cases[];
extern const uint32_t     codec_case_count;

/** @brief  Codec state in RAM since the last open, bytes. */
extern uint32_t codec_state_enc;
extern uint32_t codec_state_dec;     /* 0 if encoder and decoder share one     */

/** @brief  Anything a codec reported as wrong since the last open. */
extern uint32_t codec_errors;

/** @brief  True if this codec can conceal a lost packet (decode NULL). */
bool Codec_HasPlc(const codec_case_t *c);

/** @brief  Never returns: report and stop. In main.c. */
void Bench_Panic(const char *what);

#endif /* CODECS_H */
