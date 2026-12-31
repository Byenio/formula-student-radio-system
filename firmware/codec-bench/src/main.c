/**
  ******************************************************************************
  * @file    main.c
  * @brief   Codec bench for the master board: CPU cycles, stack and RAM.
  *
  * Runs every codec over the same signals and prints one text record per frame
  * on the debug UART (USART2 TX, PA2, J102 pin 14: the STLINK-V3's serial port,
  * 1 Mbaud, like statlink). Repeats forever, so the PC can start listening at
  * any time. The PC side is software/statlink/codec_cpu.py.
  *
  * How it measures
  * ---------------
  * Time:  DWT cycle counter around one encode or one decode call, interrupts
  *        off, no RTOS. This is the codec alone. In the radio firmware,
  *        interrupts and higher-priority tasks come on top. Between two calls
  *        the bench prints and fills the stack, so every call starts with the
  *        flash caches (1 KB / 256 B) full of other code, as in the firmware.
  * Stack: everything below the stack pointer is filled with a pattern before a
  *        call; afterwards the deepest overwritten word is the peak. Without
  *        interrupts this is the codec's own need. A FreeRTOS task needs its
  *        own frames and the saved context on top.
  *
  * The radio is held in reset and its PA is off the whole time.
  *
  * Records, each closed by *XX (XOR of the characters before the star):
  *   B,<pass>,<git>,<build>,<core clock>,<FLASH_ACR>,<gcc>      pass begins
  *   C,<case>,<name>,<samples>,<bytes>,<dump>,<loss>            one per codec
  *   T,<case>,<signal>,<frame>,<encode>,<decode>,<bytes>        cycles, packet
  *   P,<case>,<frame>,<hex>          packet   (speech, dump cases)
  *   D,<case>,<frame>,<hex>          decoded audio, int16 little-endian
  *   S,<case>,<signal>,<frames>,<stack open>,<stack encode>,<stack decode>,
  *     <state enc>,<state dec>,<errors>,<crc packets>,<crc audio>
  *   E,<pass>                                                   pass ends
  * Signals: 0 speech, 1 white noise, 2 silence, 3 speech with every 10th packet
  * lost (Opus only: Codec2 has no concealment of its own).
  ******************************************************************************
  */

#include "main.h"               /* the master's pin names */
#include "build_info.h"
#include "codecs.h"
#include <string.h>

extern const int16_t speech_start[], speech_end[];
extern uint32_t _end[];          /* linker script: first free RAM after .bss */

enum { SIG_SPEECH, SIG_NOISE, SIG_SILENCE, SIG_LOSS, SIG_COUNT };
#define SHORT_SIGNAL  8000U     /* noise and silence: 1 s */
#define LOSS_EVERY    10U
#define DUMP_SAMPLES  24000U    /* 3 s of the speech */

/* ==========================================================================
   Output
   ========================================================================== */

static char     line[1400];
static uint32_t line_len;

static void put_c(char ch)
{
  if (line_len < (sizeof(line) - 8U)) { line[line_len++] = ch; }
}

static void put_s(const char *s) { while (*s != '\0') { put_c(*s++); } }

static void put_u(uint32_t v)
{
  char     digits[10];
  uint32_t n = 0U;

  do { digits[n++] = (char)('0' + (v % 10U)); v /= 10U; } while (v != 0U);
  while (n > 0U) { put_c(digits[--n]); }
}

static void put_hex(const uint8_t *p, uint32_t n)
{
  static const char hex[] = "0123456789abcdef";
  for (uint32_t i = 0U; i < n; i++) { put_c(hex[p[i] >> 4]); put_c(hex[p[i] & 15U]); }
}

static void put_x32(uint32_t v)
{
  const uint32_t be = __REV(v);
  put_hex((const uint8_t *)&be, 4U);
}

static void comma_u(uint32_t v) { put_c(','); put_u(v); }

#if BENCH_QEMU
static uint32_t semihost(uint32_t op, const void *arg)
{
  register uint32_t    r0 __asm__("r0") = op;
  register const void *r1 __asm__("r1") = arg;
  __asm__ volatile("bkpt 0xAB" : "+r"(r0) : "r"(r1) : "memory");
  return r0;
}
static void port_write(char *s, uint32_t n) { s[n] = '\0'; semihost(0x04U, s); }

/* "k/n" on QEMU's command line runs only every n-th codec, starting at k, so
   that n emulators can share the work. See qemu.sh. */
static bool shard_has(uint32_t id)
{
  static char arg[64];
  static uint32_t block[2] = { (uint32_t)arg, sizeof(arg) };

  if (arg[0] == '\0') { semihost(0x15U, block); }
  const char *slash = strrchr(arg, '/');
  if ((slash == NULL) || (slash == arg)) { return true; }
  return (id % (uint32_t)(slash[1] - '0')) == (uint32_t)(slash[-1] - '0');
}
#else
static void port_write(char *s, uint32_t n)
{
  for (uint32_t i = 0U; i < n; i++)
  {
    while ((USART2->ISR & USART_ISR_TXE_TXFNF) == 0U) { }
    USART2->TDR = (uint8_t)s[i];
  }
}
#endif

static void end_line(void)
{
  uint8_t x = 0U;
  for (uint32_t i = 0U; i < line_len; i++) { x ^= (uint8_t)line[i]; }
  put_c('*'); put_hex(&x, 1U); put_c('\n');
  port_write(line, line_len);
  line_len = 0U;
}

void Bench_Panic(const char *what)
{
  line_len = 0U;
  put_s("X,"); put_s(what); end_line();
#if BENCH_QEMU
  semihost(0x18U, (const void *)0x20024U);          /* exit, error */
#endif
  for (;;) { }
}

/* The vector table's weak default is a silent endless loop. */
void HardFault_Handler(void)
{
  const uint32_t *frame = (const uint32_t *)__get_MSP();
  line_len = 0U;
  put_s("X,hard fault cfsr="); put_x32(SCB->CFSR);
  put_s(" sp="); put_x32((uint32_t)frame);
  end_line();
#if BENCH_QEMU
  semihost(0x18U, (const void *)0x20024U);
#endif
  for (;;) { }
}

/* ==========================================================================
   Board: the master's clock and safe pin states
   ========================================================================== */

#if BENCH_QEMU
static void board_init(void) { }
#else
void SysTick_Handler(void) { HAL_IncTick(); }       /* HAL timeouts, start-up */
void Error_Handler(void)   { for (;;) { } }

/* Copy of SystemClock_Config() in firmware/master/Core/Src/main.c, without the
   clock security system. Must stay the same: 170 MHz, 4 wait states. */
static void clock_init(void)
{
  RCC_OscInitTypeDef osc = {0};
  RCC_ClkInitTypeDef clk = {0};

  HAL_PWREx_ControlVoltageScaling(PWR_REGULATOR_VOLTAGE_SCALE1_BOOST);

  osc.OscillatorType = RCC_OSCILLATORTYPE_HSE;
  osc.HSEState       = RCC_HSE_ON;
  osc.PLL.PLLState   = RCC_PLL_ON;
  osc.PLL.PLLSource  = RCC_PLLSOURCE_HSE;
  osc.PLL.PLLM       = RCC_PLLM_DIV3;
  osc.PLL.PLLN       = 85;
  osc.PLL.PLLP       = RCC_PLLP_DIV2;
  osc.PLL.PLLQ       = RCC_PLLQ_DIV2;
  osc.PLL.PLLR       = RCC_PLLR_DIV2;
  if (HAL_RCC_OscConfig(&osc) != HAL_OK) { Error_Handler(); }

  clk.ClockType      = RCC_CLOCKTYPE_HCLK | RCC_CLOCKTYPE_SYSCLK
                     | RCC_CLOCKTYPE_PCLK1 | RCC_CLOCKTYPE_PCLK2;
  clk.SYSCLKSource   = RCC_SYSCLKSOURCE_PLLCLK;
  clk.AHBCLKDivider  = RCC_SYSCLK_DIV1;
  clk.APB1CLKDivider = RCC_HCLK_DIV1;
  clk.APB2CLKDivider = RCC_HCLK_DIV1;
  if (HAL_RCC_ClockConfig(&clk, FLASH_LATENCY_4) != HAL_OK) { Error_Handler(); }
}

static void pins_init(void)
{
  GPIO_InitTypeDef gpio = {0};

  __HAL_RCC_GPIOA_CLK_ENABLE();
  __HAL_RCC_GPIOB_CLK_ENABLE();
  __HAL_RCC_GPIOC_CLK_ENABLE();
  __HAL_RCC_USART2_CLK_ENABLE();

  /* As MX_GPIO_Init leaves them: radio in reset, PA and LNA off, chip select
     high, RS-485 driver off, LEDs off. */
  HAL_GPIO_WritePin(GPIOC, RS485_RE_DE_Pin, GPIO_PIN_RESET);
  HAL_GPIO_WritePin(GPIOA, CAN_STB_Pin | CAN_SHDN_Pin | STATUS_LED1_Pin, GPIO_PIN_RESET);
  HAL_GPIO_WritePin(GPIOB, E28_RX_EN_Pin | E28_NRESET_Pin | STATUS_LED2_Pin | E28_TX_EN_Pin,
                    GPIO_PIN_RESET);
  HAL_GPIO_WritePin(GPIOB, E28_CS_Pin, GPIO_PIN_SET);

  gpio.Mode  = GPIO_MODE_OUTPUT_PP;
  gpio.Pull  = GPIO_NOPULL;
  gpio.Speed = GPIO_SPEED_FREQ_LOW;
  gpio.Pin   = RS485_RE_DE_Pin;
  HAL_GPIO_Init(GPIOC, &gpio);
  gpio.Pin   = CAN_STB_Pin | CAN_SHDN_Pin | STATUS_LED1_Pin;
  HAL_GPIO_Init(GPIOA, &gpio);
  gpio.Pin   = E28_RX_EN_Pin | E28_NRESET_Pin | E28_CS_Pin | STATUS_LED2_Pin | E28_TX_EN_Pin;
  HAL_GPIO_Init(GPIOB, &gpio);

  gpio.Pin       = GPIO_PIN_2;                      /* statlink's TX pin */
  gpio.Mode      = GPIO_MODE_AF_PP;
  gpio.Speed     = GPIO_SPEED_FREQ_MEDIUM;
  gpio.Alternate = GPIO_AF7_USART2;
  HAL_GPIO_Init(GPIOA, &gpio);
}

static void board_init(void)
{
  HAL_Init();
  clock_init();
  pins_init();

  USART2->CR1 = 0U;
  USART2->BRR = (HAL_RCC_GetPCLK1Freq() + 500000U) / 1000000U;
  USART2->CR1 = USART_CR1_FIFOEN | USART_CR1_TE;
  USART2->CR1 |= USART_CR1_UE;

  SysTick->CTRL = 0U;
}
#endif

/* ==========================================================================
   Measuring one call
   ========================================================================== */

#define PATTERN     0xA5C35A3CUL
#define STACK_FLOOR (&_end[16])

static void stack_fill(void)
{
  uint32_t *const top = (uint32_t *)(__get_MSP() - 32U);
  for (uint32_t *p = STACK_FLOOR; p < top; p++) { *p = PATTERN; }
}

/* Bytes used below sp. */
static uint32_t stack_peak(uint32_t sp)
{
  const uint32_t *p = STACK_FLOOR;
  while ((*p == PATTERN) && ((uint32_t)p < sp)) { p++; }
  if (p == STACK_FLOOR) { Bench_Panic("stack full"); }
  return sp - (uint32_t)p;
}

typedef struct { uint32_t cycles, stack; } cost_t;

#define MEASURE(cost, call)                                                     \
  do {                                                                          \
    stack_fill();                                                               \
    const uint32_t sp_ = __get_MSP();                                           \
    __DSB(); __ISB();                                                           \
    const uint32_t t0_ = DWT->CYCCNT;                                           \
    call;                                                                       \
    __DSB();                                                                    \
    (cost).cycles = DWT->CYCCNT - t0_;                                          \
    const uint32_t s_ = stack_peak(sp_);                                        \
    if (s_ > (cost).stack) { (cost).stack = s_; }                               \
  } while (0)

static uint32_t crc32(uint32_t crc, const void *data, uint32_t n)
{
  const uint8_t *p = data;
  crc = ~crc;
  while (n-- > 0U)
  {
    crc ^= *p++;
    for (uint32_t b = 0U; b < 8U; b++) { crc = (crc >> 1) ^ (0xEDB88320U & (0U - (crc & 1U))); }
  }
  return ~crc;
}

/* ==========================================================================
   One codec over one signal
   ========================================================================== */

static uint32_t rng;

static void next_frame(uint32_t signal, uint32_t start, int16_t *pcm, uint32_t n)
{
  for (uint32_t i = 0U; i < n; i++)
  {
    if (signal == SIG_NOISE)
    {
      rng ^= rng << 13; rng ^= rng >> 17; rng ^= rng << 5;
      pcm[i] = (int16_t)((int32_t)(rng & 0x3FFFU) - 0x2000);    /* +-8192 */
    }
    else
    {
      pcm[i] = (signal == SIG_SILENCE) ? 0 : speech_start[start + i];
    }
  }
}

static void run(uint32_t id, uint32_t signal)
{
  static int16_t  in[MAX_FRAME], out[MAX_FRAME];
  static uint8_t  packet[MAX_PACKET];
  const codec_case_t *c = &codec_cases[id];
  const uint32_t samples = ((signal == SIG_NOISE) || (signal == SIG_SILENCE))
                         ? SHORT_SIGNAL : (uint32_t)(speech_end - speech_start);
  const uint32_t frames  = samples / c->frame;
  cost_t   o = {0}, e = {0}, d = {0};
  uint32_t crc_packets = 0U, crc_audio = 0U;

  rng = 1U;
  codec_errors = 0U;
  codec_state_enc = 0U;
  codec_state_dec = 0U;
  MEASURE(o, c->open(c));

  for (uint32_t f = 0U; f < frames; f++)
  {
    const bool lost = (signal == SIG_LOSS) && ((f % LOSS_EVERY) == (LOSS_EVERY - 1U));
    const bool dump = c->dump && (signal == SIG_SPEECH) && ((f * c->frame) < DUMP_SAMPLES);

    next_frame(signal, f * c->frame, in, c->frame);
    if (c->before != NULL) { c->before(in); }
    uint32_t len = 0U;
    MEASURE(e, len = c->encode(in, packet));
    MEASURE(d, c->decode(lost ? NULL : packet, len, out));
    if (c->after != NULL) { c->after(out); }

    crc_packets = crc32(crc_packets, packet, len);
    crc_audio   = crc32(crc_audio, out, c->frame * 2U);

    put_c('T'); comma_u(id); comma_u(signal); comma_u(f);
    comma_u(e.cycles); comma_u(d.cycles); comma_u(len); end_line();
    if (dump)
    {
      put_c('P'); comma_u(id); comma_u(f); put_c(','); put_hex(packet, len); end_line();
      put_c('D'); comma_u(id); comma_u(f); put_c(',');
      put_hex((const uint8_t *)out, c->frame * 2U); end_line();
    }
  }

  put_c('S'); comma_u(id); comma_u(signal); comma_u(frames);
  comma_u(o.stack); comma_u(e.stack); comma_u(d.stack);
  comma_u(codec_state_enc); comma_u(codec_state_dec); comma_u(codec_errors);
  put_c(','); put_x32(crc_packets); put_c(','); put_x32(crc_audio); end_line();
}

/* ========================================================================== */

int main(void)
{
  board_init();
  __disable_irq();

  CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;
  DWT->CTRL |= DWT_CTRL_CYCCNTENA_Msk;

  for (uint32_t pass = 1U; ; pass++)
  {
    put_c('B'); comma_u(pass);
    put_s("," FW_BUILD_GIT "," FW_BUILD_TYPE);
#if BENCH_QEMU
    put_s(",0,0,");
#else
    comma_u(SystemCoreClock); comma_u(FLASH->ACR); put_c(',');
#endif
    put_s(__VERSION__); end_line();

    for (uint32_t i = 0U; i < codec_case_count; i++)
    {
      const codec_case_t *c = &codec_cases[i];
      put_c('C'); comma_u(i); put_c(','); put_s(c->name);
      comma_u(c->frame); comma_u(c->packet); comma_u(c->dump ? 1U : 0U);
      comma_u(c->loss ? 1U : 0U); end_line();
    }

    for (uint32_t i = 0U; i < codec_case_count; i++)
    {
#if BENCH_QEMU
      if (!shard_has(i)) { continue; }
#else
      HAL_GPIO_TogglePin(STATUS_LED1_GPIO_Port, STATUS_LED1_Pin);
#endif
      for (uint32_t s = 0U; s < SIG_COUNT; s++)
      {
        if ((s != SIG_LOSS) || codec_cases[i].loss) { run(i, s); }
      }
    }

    put_c('E'); comma_u(pass); end_line();
#if BENCH_QEMU
    semihost(0x18U, (const void *)0x20026U);        /* exit, success */
#endif
  }
}
