/**
  ******************************************************************************
  * @file    e28_radio.c
  * @brief   Radio configuration and packet transport. See e28_radio.h.
  ******************************************************************************
  */

#include "e28_radio.h"
#include "e28_port.h"
#include <string.h>

#if E28_USE_RTOS
#include "cmsis_os2.h"
#endif
#include "link_proto.h"
#include "perf.h"

/* Only the car board has audio hardware. Guarding the include (not just the
   code) keeps the base station from needing audio.c at all. */
#if E28_ROLE_TRANSMITTER
#include "audio.h"
#include "ptt.h"
#include "rs485.h"
#else
/* The base station relays to the PC instead of having audio hardware. */
#include "usb_link.h"
#endif

/* ---- Configuration choices ------------------------------------------------
   The PHY is chosen at build time by RADIO_PHY (link_proto.h); everything
   that differs between the two lives in this block. */
#if RADIO_PHY == RADIO_PHY_GFSK

/* GFSK at 1 Mb/s with 1.2 MHz bandwidth: the first link, chosen because it
   has the fewest parameters that can be wrong -- when a packet fails to
   arrive, the suspect list should be short.

   An 84-byte voice packet is 768 bits, 0.77 ms on air (radio.airtime measures
   ~0.98 ms including the send overhead), about 8% of the channel at 100
   frames/s. */
#define RADIO_PACKET_TYPE           E28_PACKET_TYPE_GFSK
#define RADIO_MOD_PARAM1            E28_GFSK_BR_1_000_BW_1_2  /* bit rate + BW */
#define RADIO_MOD_PARAM2            E28_GFSK_MOD_IND_1_00     /* mod index     */
#define RADIO_MOD_PARAM3            E28_MOD_SHAPING_BT_0_5    /* BT            */

#define RADIO_PREAMBLE              E28_PREAMBLE_32_BITS
#define RADIO_SYNCWORD_LEN          E28_SYNCWORD_LEN_5_BYTE
#define RADIO_SYNCWORD_MATCH        E28_RX_MATCH_SYNCWORD_1
#define RADIO_HEADER_TYPE           E28_PACKET_VARIABLE_LENGTH
#define RADIO_CRC_LEN               E28_CRC_2_BYTES
#define RADIO_WHITENING             E28_WHITENING_ON

#define RADIO_SYNCWORD_REG          E28_REG_SYNCWORD1
#define RADIO_MAX_PAYLOAD           E28_MAX_PAYLOAD

#else   /* RADIO_PHY_FLRC */

/* FLRC at 650 kb/s raw, 0.6 MHz bandwidth, coding rate 3/4 (0.488 Mb/s
   effective): -103 dBm at PER 1% against -88 for the GFSK above (datasheet
   Table 6-5), the largest sensitivity step that still carries voice.

   Cost: ~2x airtime. An 84-byte voice packet is 85 uncoded bits (32 AGC
   preamble + 21 preamble + 32 sync) plus ceil((16 header + 672 + 16 CRC +
   6 tail) * 4/3) = 947 coded bits, 1032 bits = 1.59 ms (section 7.3.4), about
   16% of the channel at 100 frames/s. Settings and their reasons: DECISIONS
   R20. */
#define RADIO_PACKET_TYPE           E28_PACKET_TYPE_FLRC
#define RADIO_MOD_PARAM1            E28_FLRC_BR_0_650_BW_0_6  /* bit rate + BW */
#define RADIO_MOD_PARAM2            E28_FLRC_CR_3_4           /* coding rate   */
#define RADIO_MOD_PARAM3            E28_MOD_SHAPING_BT_0_5    /* BT            */

/* AGC preamble: 32 bits, the maximum. The minimum at 650 kb/s is 16 (Table
   14-34); the extra 16 bits cost 25 us per packet and give the AGC more time
   to settle on weak packets, which is exactly where FLRC is meant to work. */
#define RADIO_PREAMBLE              E28_PREAMBLE_32_BITS
#define RADIO_SYNCWORD_LEN          E28_FLRC_SYNCWORD_LEN_P32S
#define RADIO_SYNCWORD_MATCH        E28_RX_MATCH_SYNCWORD_1
#define RADIO_HEADER_TYPE           E28_PACKET_VARIABLE_LENGTH
#define RADIO_CRC_LEN               E28_FLRC_CRC_2_BYTES      /* 0x10, not 0x20 */
#define RADIO_WHITENING             E28_WHITENING_OFF         /* FLRC normal   */

#define RADIO_SYNCWORD_REG          E28_REG_FLRC_SYNCWORD1
#define RADIO_MAX_PAYLOAD           E28_FLRC_MAX_PAYLOAD

#endif

#define RADIO_DEFAULT_CHANNEL       2U     /* 2452 MHz, between Wi-Fi 6 and 11 */

/* Bench testing: two boards on one desk, each with 27 dB of PA gain. At full
   power the receiver front end saturates and performance gets *worse*, which
   is a genuinely confusing failure. For the car use E28_TX_POWER_RACE_DBM
   (same value, but it assumes the attenuators; see e28.h). Overridable from
   the build (-DRADIO_TX_POWER_DBM=...) so a power sweep needs no source edit;
   the value in use is reported as stats field radio.tx_power. */
#ifndef RADIO_TX_POWER_DBM
#define RADIO_TX_POWER_DBM          E28_TX_POWER_BENCH_DBM
#endif

/* High-sensitivity receive mode (RxGain bits 7:6 = 3): up to 3 dB better
   noise figure for ~700 uA. 1 = on (the shipped setting). Set to 0 from the
   build only for the A/B comparison; the mode the chip actually ended up in
   is read back and reported as stats field radio.rx_gain (3 = on, 0 = off). */
#ifndef RADIO_RX_HIGH_SENSITIVITY
#define RADIO_RX_HIGH_SENSITIVITY   1
#endif

/* While transmitting, pause and listen every this many frames. Zero disables
   it, which is the default: a transmitting station is deaf, so this only
   earns its 2% of uplink if something actually needs to reach the car
   mid-transmission. With mic state shown on the steering wheel there is
   nothing to send, so it stays off. Set to 50 to re-enable, and the control
   handling below is already in place. */
#ifndef RADIO_LISTEN_EVERY_FRAMES
#define RADIO_LISTEN_EVERY_FRAMES   0U
#endif

/* How long that listening pause lasts. Long enough for a packet already in
   flight to land, short enough to be inaudible. */
#ifndef RADIO_LISTEN_WINDOW_MS
#define RADIO_LISTEN_WINDOW_MS      12U
#endif

/* Nothing received for this long: re-arm the receiver in case it has stopped
   working (radio.rx_rearms). It used to be 2 s, on the base station only, and
   that is how long the link went dead each time it was needed (DECISIONS
   R37). Re-arming a healthy receiver costs a fraction of a millisecond of
   listening, so 250 ms is cheap even when nobody transmits. */
#ifndef RADIO_RX_IDLE_MS
#define RADIO_RX_IDLE_MS            250U
#endif

/* This many sends in a row without a TxDone: treat the radio as locked up.
   A single one happens now and then and needs nothing. */
#define RADIO_TX_FAILS_MAX          5U

/* Between two attempts to bring a locked-up radio back. */
#define RADIO_RECOVER_RETRY_MS      1000U

/* Bench test of the recovery, never for a real build: every this many seconds
   put the radio to sleep. BUSY then stays high, as in erratum 16.1. */
#ifndef RADIO_TEST_LOCKUP_S
#define RADIO_TEST_LOCKUP_S         0U
#endif

/* Chosen for a balanced run of transitions -- a sync word that is mostly
   zeros or mostly ones correlates poorly and false-triggers on noise.

   FLRC takes the first four bytes. They also clear the FLRC errata for CR 3/4
   (datasheet section 16.4): the first 16 bits must not be 0x8C38 or 0x630E
   (0x5AC3 is neither) and the last 16 must not be below 0x3F00 (0x9669). */
#if RADIO_PHY == RADIO_PHY_GFSK
static const uint8_t radio_syncword[5] = { 0x5AU, 0xC3U, 0x96U, 0x69U, 0xA5U };
#else
static const uint8_t radio_syncword[4] = { 0x5AU, 0xC3U, 0x96U, 0x69U };
#endif

/* ---- State ---------------------------------------------------------------- */

static uint32_t tx_count;
static uint32_t rx_count;
static uint32_t crc_error_count;
static volatile int8_t  last_rssi;
static volatile uint16_t last_irq;
static volatile uint8_t rx_gain_mode = 0xFFU;   /* 0xFF = never read back */
static volatile uint8_t packet_type  = 0xFFU;   /* 0xFF = never read back */

static uint8_t rx_buffer[E28_MAX_PAYLOAD];
static volatile uint8_t rx_len;
static volatile bool rx_pending;

/* Bring-up visibility. dio1_count is the important one: it separates "the
   interrupt never fired" from "it fired but no packet came out", which are
   completely different faults and otherwise look identical. */
static volatile uint32_t dio1_count;
static volatile bool     config_ok;
static volatile bool     rx_armed;

/* Echo-test statistics. seq_gaps is the useful one: every gap in the
   sequence numbers is a packet that did not survive the round trip, so this
   is a direct packet-loss count for voice traffic. */
static volatile uint32_t echo_rx_count;
static volatile uint32_t seq_gaps;
static volatile uint32_t tx_timeouts;
static volatile uint32_t echo_timeouts;
/* A blocking send that woke on DIO1 but found no TxDone in the IRQ status:
   the wake-up was for something else (typically a packet that finished
   arriving just as the transmission was being started). The send is reported
   as failed although the radio may still complete it. Counted separately from
   tx_timeouts because the cause is different. */
static volatile uint32_t tx_wrong_irq;
/* The receiver was re-armed because nothing had arrived for a while. Normal
   when nobody transmits; while the other board is sending and close by, each
   one is a receiver that had stopped working (DECISIONS R37). */
static volatile uint32_t rx_rearms;
/* The radio had locked up and was reset and configured again. */
static volatile uint32_t recoveries;
static bool     radio_fault;            /*!< locked up in a way BUSY doesn't show */
static uint32_t busy_seen;              /*!< BUSY timeouts already dealt with     */

#if E28_ROLE_TRANSMITTER
static volatile uint32_t telem_sent;      /*!< telemetry packets to air     */
static volatile uint32_t audio_sent;      /*!< voice packets to air         */
static volatile uint32_t audio_yielded;   /*!< voice frames dropped for
                                               telemetry -- the cost of the
                                               priority rule, made visible  */
static volatile uint32_t telem_aggregated;/*!< payloads merged into a packet
                                               already being built          */
#endif

#if !E28_ROLE_TRANSMITTER
static volatile uint32_t usb_forwarded;   /*!< radio -> PC                  */
static volatile uint32_t air_from_usb;    /*!< PC -> radio                  */
static volatile uint32_t usb_backpressure;/*!< PC not reading fast enough   */
#endif

/* ---- SPI helper -----------------------------------------------------------
   Buffer reads and writes bypass e28.c's command helpers because they need a
   held chip select across a header plus a bulk payload. They must still use
   TransmitReceive rather than Transmit: HAL_SPI_Transmit leaves up to three
   stale bytes in the RX FIFO, which then appear at the *start* of the next
   read -- silently corrupting every received packet. Same trap as e28.c. */

/* Longest buffer transaction: the 3-byte ReadBuffer header plus a full
   payload. Sizing these by the payload alone would silently reject a
   maximum-length packet. */
#define RADIO_SPI_MAX_FRAME   (3U + E28_MAX_PAYLOAD)

static uint8_t  radio_tx_frame[RADIO_SPI_MAX_FRAME];
static uint8_t  radio_rx_frame[RADIO_SPI_MAX_FRAME];

static bool radio_spi(const uint8_t *tx, uint8_t *rx, uint16_t len)
{
  extern SPI_HandleTypeDef E28_SPI_HANDLE;

  static uint8_t dump[RADIO_SPI_MAX_FRAME];
  static const uint8_t zeros[RADIO_SPI_MAX_FRAME] = { 0 };

  if (len > RADIO_SPI_MAX_FRAME) { return false; }

  const uint8_t *ptx = (tx != NULL) ? tx : zeros;
  uint8_t       *prx = (rx != NULL) ? rx : dump;

  return (HAL_SPI_TransmitReceive(&E28_SPI_HANDLE, (uint8_t *)ptx, prx,
                                  len, 200U) == HAL_OK);
}

/* ---- Helpers -------------------------------------------------------------- */

/**
  * @brief Steer the module's PA/LNA switch.
  *
  * The E28 wraps the SX1281 in an external amplifier; TX_EN and RX_EN select
  * which path is live. Both low is the safe idle state -- leaving TX_EN
  * asserted with no transmission wastes current and, worse, leaving both
  * asserted at once is a good way to damage the front end.
  */
static void rf_switch_idle(void)
{
  HAL_GPIO_WritePin(E28_TX_EN_GPIO_Port, E28_TX_EN_Pin, GPIO_PIN_RESET);
  HAL_GPIO_WritePin(E28_RX_EN_GPIO_Port, E28_RX_EN_Pin, GPIO_PIN_RESET);
}

static void rf_switch_tx(void)
{
  HAL_GPIO_WritePin(E28_RX_EN_GPIO_Port, E28_RX_EN_Pin, GPIO_PIN_RESET);
  HAL_GPIO_WritePin(E28_TX_EN_GPIO_Port, E28_TX_EN_Pin, GPIO_PIN_SET);
}

static void rf_switch_rx(void)
{
  HAL_GPIO_WritePin(E28_TX_EN_GPIO_Port, E28_TX_EN_Pin, GPIO_PIN_RESET);
  HAL_GPIO_WritePin(E28_RX_EN_GPIO_Port, E28_RX_EN_Pin, GPIO_PIN_SET);
}

static uint32_t channel_to_hz(uint8_t channel)
{
  switch (channel)
  {
    case 0U:  return E28_CHANNEL_0_HZ;
    case 1U:  return E28_CHANNEL_1_HZ;
    case 2U:  return E28_CHANNEL_2_HZ;
    default:  return E28_CHANNEL_3_HZ;
  }
}

static bool radio_set_frequency(uint32_t hz)
{
  /* The chip wants frequency as a 24-bit multiple of its 52 MHz reference
     divided by 2^18 (about 198.36 Hz per step). Done in 64-bit integer maths
     rather than the reference driver's double, so there is no float
     dependency and no rounding surprise. */
  uint32_t reg = (uint32_t)(((uint64_t)hz << 18) / 52000000ULL);

  uint8_t params[3];
  params[0] = (uint8_t)((reg >> 16) & 0xFFU);
  params[1] = (uint8_t)((reg >> 8) & 0xFFU);
  params[2] = (uint8_t)(reg & 0xFFU);

  return E28_WriteCommand(E28_CMD_SET_RFFREQUENCY, params, 3U);
}

static bool radio_clear_irq(uint16_t mask)
{
  uint8_t params[2];
  params[0] = (uint8_t)((mask >> 8) & 0xFFU);
  params[1] = (uint8_t)(mask & 0xFFU);
  return E28_WriteCommand(E28_CMD_CLR_IRQSTATUS, params, 2U);
}

static uint16_t radio_get_irq(void)
{
  uint8_t result[2] = { 0U, 0U };

  if (!E28_ReadCommand(E28_CMD_GET_IRQSTATUS, result, 2U))
  {
    return 0U;
  }
  return (uint16_t)(((uint16_t)result[0] << 8) | result[1]);
}

/* A received packet is good only if RxDone is set WITHOUT CrcError.

   On a CRC failure the radio raises both flags together ("RxDone ... does not
   mean that the packet is valid (size or CRC correct)", SX1280 datasheet
   Rev 3.3, sections 14.1.3 and 14.3.3), and the corrupt bytes sit in the
   FIFO like any other packet. Testing RxDone alone used to read, play and
   forward them, count them in radio.rx, and -- on the base station, whose
   CRC count sat in the else branch -- never count the CRC error at all
   (DECISIONS R19). */
static bool radio_rx_ok(uint16_t irq)
{
  return ((irq & (E28_IRQ_RX_DONE | E28_IRQ_CRC_ERROR)) == E28_IRQ_RX_DONE);
}

/* ---- Configuration -------------------------------------------------------- */

bool E28_Radio_Config(void)
{
  uint8_t params[8];

  rf_switch_idle();

  /* Standby first: most configuration commands are only accepted here. */
  params[0] = E28_STDBY_RC;
  if (!E28_WriteCommand(E28_CMD_SET_STANDBY, params, 1U)) { return false; }

  /* LDO rather than DC-DC. The DC-DC needs an external inductor that the
     module may or may not populate; LDO always works, at the cost of roughly
     double the current. Revisit if power budget ever matters. */
  params[0] = E28_REG_MODE_LDO;
  if (!E28_WriteCommand(E28_CMD_SET_REGULATORMODE, params, 1U)) { return false; }

  /* Receiver gain regime, read-modify-write (the other RxGain bits are not
     ours). Read back afterwards: the stats report what the chip holds, not
     what was asked for. A mismatch is not fatal -- the link works in either
     mode -- it just shows up as radio.rx_gain != the build setting. */
  {
    uint8_t gain = 0U;
    if (!E28_ReadRegister(E28_REG_RXGAIN, &gain, 1U)) { return false; }
#if RADIO_RX_HIGH_SENSITIVITY
    gain = (uint8_t)(gain | E28_RXGAIN_HIGH_SENS_MASK);
#else
    gain = (uint8_t)(gain & (uint8_t)~E28_RXGAIN_HIGH_SENS_MASK);
#endif
    if (!E28_WriteRegister(E28_REG_RXGAIN, &gain, 1U)) { return false; }
    if (!E28_ReadRegister(E28_REG_RXGAIN, &gain, 1U)) { return false; }
    rx_gain_mode = (uint8_t)((gain & E28_RXGAIN_HIGH_SENS_MASK) >> E28_RXGAIN_HIGH_SENS_SHIFT);
  }

  /* Packet type MUST come first: it decides how the chip interprets every
     modulation and packet parameter byte that follows, and it also remaps the
     sync word registers. Setting it later silently invalidates everything. */
  params[0] = RADIO_PACKET_TYPE;
  if (!E28_WriteCommand(E28_CMD_SET_PACKETTYPE, params, 1U)) { return false; }

  if (!radio_set_frequency(channel_to_hz(RADIO_DEFAULT_CHANNEL))) { return false; }

  /* Both buffers start at offset 0. The 256-byte FIFO is shared between Tx
     and Rx, but never used for both at once on a half-duplex link. */
  params[0] = 0x00U;   /* Tx base */
  params[1] = 0x00U;   /* Rx base */
  if (!E28_WriteCommand(E28_CMD_SET_BUFFERBASEADDR, params, 2U)) { return false; }

  params[0] = RADIO_MOD_PARAM1;
  params[1] = RADIO_MOD_PARAM2;
  params[2] = RADIO_MOD_PARAM3;
  if (!E28_WriteCommand(E28_CMD_SET_MODULATIONPARAMS, params, 3U)) { return false; }

  params[0] = RADIO_PREAMBLE;
  params[1] = RADIO_SYNCWORD_LEN;
  params[2] = RADIO_SYNCWORD_MATCH;
  params[3] = RADIO_HEADER_TYPE;
  params[4] = RADIO_MAX_PAYLOAD;  /* RX: longest packet accepted (DECISIONS R9) */
  params[5] = RADIO_CRC_LEN;
  params[6] = RADIO_WHITENING;
  if (!E28_WriteCommand(E28_CMD_SET_PACKETPARAMS, params, 7U)) { return false; }

  /* Written after SetPacketType, because the sync word register block moves
     depending on packet type. Note the self-test scribbles a test pattern
     over this same register -- this call is what puts it right. */
  if (!E28_WriteRegister(RADIO_SYNCWORD_REG, radio_syncword, sizeof(radio_syncword)))
  {
    return false;
  }

  /* Read the packet type back, so the stats report the PHY the chip is
     actually running (radio.phy), not the one the build asked for -- the same
     idea as radio.rx_gain. Both boards must show the same value. */
  {
    uint8_t type = 0xFFU;
    if (!E28_ReadCommand(E28_CMD_GET_PACKETTYPE, &type, 1U)) { return false; }
    packet_type = type;
  }

  if (!E28_SetTxPower(RADIO_TX_POWER_DBM, E28_RAMP_20_US)) { return false; }

  /* Enable the interrupts we care about globally, but route only the ones
     that need a fast response to DIO1. CRC errors and timeouts are worth
     knowing about, so they come through too -- a link that is receiving but
     failing CRC looks identical to a dead link unless you count them. */
  {
    const uint16_t irq_mask  = E28_IRQ_TX_DONE | E28_IRQ_RX_DONE |
                               E28_IRQ_CRC_ERROR | E28_IRQ_RX_TX_TIMEOUT;
    const uint16_t dio1_mask = irq_mask;

    params[0] = (uint8_t)((irq_mask >> 8) & 0xFFU);
    params[1] = (uint8_t)(irq_mask & 0xFFU);
    params[2] = (uint8_t)((dio1_mask >> 8) & 0xFFU);
    params[3] = (uint8_t)(dio1_mask & 0xFFU);
    params[4] = 0x00U;  params[5] = 0x00U;   /* DIO2 unused */
    params[6] = 0x00U;  params[7] = 0x00U;   /* DIO3 unused */

    if (!E28_WriteCommand(E28_CMD_SET_DIOIRQPARAMS, params, 8U)) { return false; }
  }

  (void)radio_clear_irq(E28_IRQ_ALL);

  return E28_WaitReady(100U);
}

bool E28_Radio_SetChannel(uint8_t channel)
{
  return radio_set_frequency(channel_to_hz(channel % E28_CHANNEL_COUNT));
}

/* ---- Recovery --------------------------------------------------------------

   A locked-up radio holds BUSY high and ignores every command, and only its
   reset line gets it back. The reset used to happen at start-up only, so such
   a board stayed silent until someone restarted it (DECISIONS R37). Both loops
   now ask radio_locked_up() on every pass. */

static bool radio_locked_up(void)
{
  return radio_fault || (E28_GetBusyTimeouts() != busy_seen);
}

/* Reset and configure. Leaves the radio in standby: the caller arms receive.
   Goes back to the default channel, the only one in use. */
static bool radio_recover(void)
{
  recoveries++;
  E28_Reset();
  radio_fault = !E28_Radio_Config();
  busy_seen   = E28_GetBusyTimeouts();
  E28_Port_ClearDio1();
  return !radio_fault;
}

#if RADIO_TEST_LOCKUP_S > 0U
static void radio_test_lockup(void)
{
  static uint32_t last;

  if ((E28_Port_Now() - last) >= (RADIO_TEST_LOCKUP_S * 1000U))
  {
    const uint8_t stdby = E28_STDBY_RC;
    const uint8_t cold  = 0x00U;

    last = E28_Port_Now();
    (void)E28_WriteCommand(E28_CMD_SET_STANDBY, &stdby, 1U);
    (void)E28_WriteCommand(E28_CMD_SET_SLEEP, &cold, 1U);
  }
}
#endif

/* ---- Transmit ------------------------------------------------------------- */

static bool radio_send_impl(const uint8_t *data, uint8_t len);

/* Timed wrapper: the radio.send section is the SPI upload of the packet plus
   the commands that start transmission -- the CPU and bus cost of one send,
   not the airtime, which radio.airtime measures separately on the master. */
bool E28_Radio_Send(const uint8_t *data, uint8_t len)
{
  PERF_BEGIN(PERF_RADIO_SEND);
  const bool ok = radio_send_impl(data, len);
  PERF_END(PERF_RADIO_SEND);
  return ok;
}

static bool radio_send_impl(const uint8_t *data, uint8_t len)
{
  if (data == NULL || len == 0U) { return false; }

  /* Length on air. FLRC refuses payloads shorter than 6 bytes (Table 14-38),
     so a shorter packet is padded with zeros; the receiver trims it back to
     the length in the link header (radio_read_packet). Nothing sends one that
     short today -- the smallest is a 4-byte header plus a telemetry record --
     so this only keeps a future control message from vanishing. */
  uint8_t air_len = len;
#if RADIO_PHY == RADIO_PHY_FLRC
  if (len > RADIO_MAX_PAYLOAD) { return false; }
  if (air_len < E28_FLRC_MIN_PAYLOAD) { air_len = E28_FLRC_MIN_PAYLOAD; }
#endif

  if (!E28_WaitReady(100U)) { return false; }

  /* Leave receive BEFORE touching the FIFO.

     Both boards keep the radio in receive between transmissions, and this
     function used to start uploading straight away. Uploading takes 0.6-0.8 ms
     of SPI, and during that time the radio was still receiving:

       - a packet arriving then was written into the same FIFO, at the same
         offset, as the packet being uploaded;
       - its RxDone raised DIO1, and the caller's wait for TxDone woke on that
         edge instead. Both callers took any DIO1 as "transmission finished"
         and switched the RF path to idle -- while the radio was still
         transmitting. That packet went out through a switched-off antenna
         path, and the received one was never read.

     Invisible until both ends transmit at once (pit PTT + telemetry): then the
     car's voice stuttered and the pit's telemetry fell to a few packets/s.

     Standby first ends the receive -- a packet half-received at this instant
     is lost, which on a half-duplex link it always was -- and only then are
     the interrupt status and the DIO1 notification cleared, so nothing stale
     can be mistaken for this transmission's TxDone. */
  {
    uint8_t stdby = E28_STDBY_RC;
    if (!E28_WriteCommand(E28_CMD_SET_STANDBY, &stdby, 1U)) { return false; }
  }
  rf_switch_idle();
  (void)radio_clear_irq(E28_IRQ_ALL);
  E28_Port_ClearDio1();

  if (!E28_WaitReady(100U)) { return false; }

  /* Opcode, offset and payload assembled into ONE frame and sent in ONE
     transfer. Splitting this across two HAL calls with CS held low makes the
     peripheral restart mid-transaction, which emits a stray clock edge -- the
     far end then receives every byte shifted left by one bit. */
  radio_tx_frame[0] = E28_CMD_WRITE_BUFFER;
  radio_tx_frame[1] = 0x00U;               /* offset into the radio FIFO */
  memcpy(&radio_tx_frame[2], data, len);
#if RADIO_PHY == RADIO_PHY_FLRC
  memset(&radio_tx_frame[2U + len], 0, (size_t)(air_len - len));
#endif

  HAL_GPIO_WritePin(E28_CS_GPIO_Port, E28_CS_Pin, GPIO_PIN_RESET);
  {
    bool ok = radio_spi(radio_tx_frame, NULL, (uint16_t)(2U + air_len));

    HAL_GPIO_WritePin(E28_CS_GPIO_Port, E28_CS_Pin, GPIO_PIN_SET);
    if (!ok) { return false; }
  }

  /* Variable-length mode still needs the length declared in packet params. */
  {
    uint8_t pp[7];
    pp[0] = RADIO_PREAMBLE;
    pp[1] = RADIO_SYNCWORD_LEN;
    pp[2] = RADIO_SYNCWORD_MATCH;
    pp[3] = RADIO_HEADER_TYPE;
    pp[4] = air_len;
    pp[5] = RADIO_CRC_LEN;
    pp[6] = RADIO_WHITENING;
    if (!E28_WriteCommand(E28_CMD_SET_PACKETPARAMS, pp, 7U)) { return false; }
  }

  rf_switch_tx();

  /* Single-shot: period count 0 means no timeout, and the radio drops back to
     standby once the packet is out. */
  {
    uint8_t tx[3];
    tx[0] = E28_TICK_1000_US;
    tx[1] = 0x00U;
    tx[2] = 0x00U;
    if (!E28_WriteCommand(E28_CMD_SET_TX, tx, 3U))
    {
      rf_switch_idle();
      return false;
    }
  }

  tx_count++;
  return true;
}

/* ---- Receive -------------------------------------------------------------- */

bool E28_Radio_StartRx(void)
{
  uint8_t rx[3];

  /* Configure from standby, never while receiving. After a packet the radio
     is there already; after an idle timeout or a lost interrupt it is not. */
  rx[0] = E28_STDBY_RC;
  if (!E28_WriteCommand(E28_CMD_SET_STANDBY, rx, 1U))
  {
    rf_switch_idle();
    return false;
  }

  (void)radio_clear_irq(E28_IRQ_ALL);

  /* Restore the maximum payload length before every receive.

     In variable-length mode the PayloadLength field of SetPacketParams is not
     only "how long the next transmission is" -- for the receiver it is the
     longest packet it will accept. radio_send_impl() sets it to the length of
     each packet it sends and nothing ever set it back, so after a transmit the
     radio silently discarded every incoming packet longer than the last one
     it sent: no RxDone, no CRC error, nothing on DIO1.

     Found in the baseline matrix: with telemetry running, the car board sends
     ~60-byte telemetry packets, then cannot hear the pit's 84-byte voice
     packets at all (scenario 6: master radio.rx = 0, against 100/s in
     scenario 3, where the master had never transmitted since boot). The base
     station had the same latent fault: after sending one 84-byte voice
     packet it would drop any aggregated telemetry packet longer than that.

     One extra SPI command per StartRx, a few microseconds. */
  {
    uint8_t pp[7];
    pp[0] = RADIO_PREAMBLE;
    pp[1] = RADIO_SYNCWORD_LEN;
    pp[2] = RADIO_SYNCWORD_MATCH;
    pp[3] = RADIO_HEADER_TYPE;
    pp[4] = RADIO_MAX_PAYLOAD;
    pp[5] = RADIO_CRC_LEN;
    pp[6] = RADIO_WHITENING;
    if (!E28_WriteCommand(E28_CMD_SET_PACKETPARAMS, pp, 7U)) { return false; }
  }

  rf_switch_rx();

  /* Period count 0 = single receive: wait without a timeout, take one packet
     and go to standby. Whoever handles the packet must call this again.

     Not 0xFFFF (continuous), which this used until 2026-12-30: in busy radio
     traffic a continuous receiver can lock up with BUSY stuck high, and
     single receive is the manufacturer's remedy (SX1280 datasheet Rev 3.3,
     erratum 16.1). The base station did stop receiving for 2 s at a time in
     GFSK (DECISIONS R37). */
  rx[0] = E28_TICK_1000_US;
  rx[1] = 0x00U;
  rx[2] = 0x00U;

  if (!E28_WriteCommand(E28_CMD_SET_RX, rx, 3U))
  {
    rf_switch_idle();
    return false;
  }
  return true;
}

/**
  * @brief Pull a completed packet out of the radio FIFO.
  */
static void radio_read_packet(void)
{
  uint8_t status[2] = { 0U, 0U };
  uint8_t len;
  uint8_t offset;

  if (!E28_ReadCommand(E28_CMD_GET_RXBUFFERSTATUS, status, 2U)) { return; }

  len    = status[0];
  offset = status[1];

  if (len == 0U || len > RADIO_MAX_PAYLOAD) { return; }

  /* ReadBuffer: opcode, offset, one NOP, then the data -- again as a single
     frame in a single transfer, for the same reason as the write path. */
  {
    if (!E28_WaitReady(100U)) { return; }

    memset(radio_tx_frame, 0, (size_t)(3U + len));
    radio_tx_frame[0] = E28_CMD_READ_BUFFER;
    radio_tx_frame[1] = offset;
    radio_tx_frame[2] = 0x00U;             /* NOP before data clocks out */

    HAL_GPIO_WritePin(E28_CS_GPIO_Port, E28_CS_Pin, GPIO_PIN_RESET);

    bool ok = radio_spi(radio_tx_frame, radio_rx_frame, (uint16_t)(3U + len));

    HAL_GPIO_WritePin(E28_CS_GPIO_Port, E28_CS_Pin, GPIO_PIN_SET);

    if (ok)
    {
      memcpy(rx_buffer, &radio_rx_frame[3], len);
#if RADIO_PHY == RADIO_PHY_FLRC
      /* Undo the minimum-length padding of radio_send_impl: the link header
         says how long the packet really is. Everything downstream (the USB
         framing to the PC in particular) sizes the packet from that header,
         so a padded length would fail its CRC there. Only ever shortens. */
      if ((len >= LINK_HEADER_LEN) &&
          ((uint16_t)(LINK_HEADER_LEN + rx_buffer[2]) < (uint16_t)len))
      {
        len = (uint8_t)(LINK_HEADER_LEN + rx_buffer[2]);
      }
#endif
      rx_len     = len;
      rx_pending = true;
      rx_count++;
    }
  }

  /* GFSK and FLRC report sync RSSI in byte 1, not byte 0 -- byte 0 is where
     LoRa puts its packet RSSI (datasheet Table 11-65, one layout for GFSK,
     FLRC and BLE). Encoding is -value/2 dBm either way. Diagnostic only, so a
     wrong index here costs nothing but a misleading number. */
  {
    uint8_t pkt_status[5] = { 0U };
    if (E28_ReadCommand(E28_CMD_GET_PACKETSTATUS, pkt_status, 5U))
    {
      last_rssi = (int8_t)-((int16_t)pkt_status[1] / 2);
    }
  }
}

bool E28_Radio_GetRxPacket(uint8_t *buf, uint8_t *len, uint8_t max_len)
{
  if (!rx_pending || buf == NULL || len == NULL) { return false; }

  uint8_t n = (rx_len < max_len) ? rx_len : max_len;

  for (uint8_t i = 0U; i < n; i++)
  {
    buf[i] = rx_buffer[i];
  }

  *len       = n;
  rx_pending = false;
  return true;
}

/* ---- Counters ------------------------------------------------------------- */

uint32_t E28_Radio_GetTxCount(void)        { return tx_count; }
uint32_t E28_Radio_GetRxCount(void)        { return rx_count; }
uint32_t E28_Radio_GetCrcErrorCount(void)  { return crc_error_count; }
int8_t   E28_Radio_GetLastRssi(void)       { return last_rssi; }
int32_t  E28_Radio_GetTxPowerDbm(void)     { return (int32_t)RADIO_TX_POWER_DBM; }
uint32_t E28_Radio_GetRxGainMode(void)     { return rx_gain_mode; }
uint32_t E28_Radio_GetPacketType(void)     { return packet_type; }
uint16_t E28_Radio_GetLastIrq(void)        { return last_irq; }

/* ---- DIO1 interrupt ------------------------------------------------------- */

void E28_Dio1Callback(void)
{
  dio1_count++;
  E28_Port_SignalDio1();
}

uint32_t E28_Radio_GetDio1Count(void)  { return dio1_count; }
uint32_t E28_Radio_GetTxTimeouts(void) { return tx_timeouts; }
uint32_t E28_Radio_GetTxWrongIrq(void) { return tx_wrong_irq; }
uint32_t E28_Radio_GetRxRearms(void)   { return rx_rearms; }
uint32_t E28_Radio_GetRecoveries(void) { return recoveries; }
uint32_t E28_Radio_GetEchoRxCount(void){ return echo_rx_count; }
uint32_t E28_Radio_GetSeqGaps(void)    { return seq_gaps; }
#if E28_ROLE_TRANSMITTER
uint32_t E28_Radio_GetTelemSent(void)  { return telem_sent; }
uint32_t E28_Radio_GetAudioSent(void)  { return audio_sent; }
uint32_t E28_Radio_GetAudioYielded(void){ return audio_yielded; }
uint32_t E28_Radio_GetTelemAggregated(void) { return telem_aggregated; }
#endif
bool     E28_Radio_IsConfigured(void)  { return config_ok; }
bool     E28_Radio_IsRxArmed(void)     { return rx_armed; }

/* ---- Radio driving -------------------------------------------------------

   Two shapes, because the two boards have different constraints.

   Car board (RTOS): a blocking loop paced by the audio task. Capture ->
   encode -> transmit -> listen for the echo -> decode -> playback. Blocking is
   fine because FreeRTOS keeps the audio task running underneath it.

   Base station (bare metal): a non-blocking state machine polled from the main
   loop, because there is no scheduler to run USB while we wait. Receive ->
   retransmit. Blocking here would stall the USB stack.
   -------------------------------------------------------------------------- */

#if E28_USE_RTOS

/* Blocking send: hand the frame over and wait for TxDone. */
static bool radio_send_blocking(const uint8_t *packet, uint8_t len,
                                uint32_t timeout_ms)
{
  static uint32_t tx_fails;     /* in a row */

  /* Clear here rather than inside the wait: we are about to start a
     transmission and want its TxDone, not a stale edge from before. */
  E28_Port_ClearDio1();

  if (!E28_Radio_Send(packet, len))
  {
    return false;
  }

  /* radio.airtime: TX started -> TxDone interrupt seen by this task. Time
     on air plus DIO1 and wake-up latency, so it sits slightly above the
     theoretical airtime; the difference is itself worth reporting. Only
     successful sends are recorded -- a timeout is counted in tx_timeouts. */
  /* Only TxDone (or the radio's own timeout) ends the wait. Any other wake-up
     is counted and waited through: switching the RF path to idle on it would
     cut this transmission off mid-air. With standby-before-send above this
     should never happen; tx_wrong_irq proves whether it does. */
  PERF_BEGIN(PERF_RADIO_AIRTIME);
  {
    const uint32_t start = E28_Port_Now();

    for (;;)
    {
      const uint32_t spent = E28_Port_Now() - start;

      if ((spent >= timeout_ms) || !E28_Port_WaitDio1(timeout_ms - spent))
      {
        tx_timeouts++;
        if (++tx_fails >= RADIO_TX_FAILS_MAX)
        {
          tx_fails    = 0U;
          radio_fault = true;
        }
        (void)radio_clear_irq(E28_IRQ_ALL);
        rf_switch_idle();
        return false;
      }

      last_irq = radio_get_irq();
      if (last_irq & (E28_IRQ_TX_DONE | E28_IRQ_RX_TX_TIMEOUT))
      {
        break;
      }
      tx_wrong_irq++;
      (void)radio_clear_irq(last_irq);
    }
  }
  PERF_END(PERF_RADIO_AIRTIME);

  tx_fails = 0U;
  (void)radio_clear_irq(E28_IRQ_ALL);
  rf_switch_idle();

  return ((last_irq & E28_IRQ_TX_DONE) != 0U);
}

#if E28_ROLE_TRANSMITTER
/**
  * @brief Deal with one packet the car board received.
  *
  * Audio goes to the speaker; control messages act immediately. Keeping this
  * in one place means the transmit-pause window and the idle listening path
  * behave identically -- an override must work the same either way.
  */
static void handle_rx_packet(uint8_t *buf, uint8_t len)
{
  if ((len < LINK_HEADER_LEN) ||
      (LINK_GET_VERSION(buf[0]) != LINK_PROTO_VERSION))
  {
    return;
  }

  uint8_t type    = LINK_GET_TYPE(buf[0]);
  uint8_t payload_len = buf[2];

  if (type == LINK_PKT_AUDIO)
  {
    (void)Audio_PutDecodedFrame(&buf[LINK_HEADER_LEN]);
    echo_rx_count++;
  }
  else if ((type == LINK_PKT_CONTROL) && (payload_len >= 2U))
  {
    if (buf[LINK_HEADER_LEN] == (uint8_t)LINK_CTRL_PTT_STATE)
    {
      /* The pit wall can key or unkey the driver's mic. This is the whole
         reason for the transmit-pause window above. */
      Ptt_SetRemote(buf[LINK_HEADER_LEN + 1U] != 0U);
    }
  }
}

/**
  * @brief Listen briefly, acting on anything that arrives.
  */
#if RADIO_LISTEN_EVERY_FRAMES > 0U
static void radio_listen_window(uint32_t window_ms)
{
  uint8_t buf[E28_MAX_PAYLOAD];
  uint8_t len = 0U;

  rf_switch_idle();
  rx_armed = E28_Radio_StartRx();

  if (E28_Port_WaitDio1(window_ms))
  {
    last_irq = radio_get_irq();

    if (radio_rx_ok(last_irq))
    {
      radio_read_packet();

      if (E28_Radio_GetRxPacket(buf, &len, sizeof(buf)))
      {
        handle_rx_packet(buf, len);
      }
    }
    if (last_irq & E28_IRQ_CRC_ERROR)
    {
      crc_error_count++;
    }

    (void)radio_clear_irq(E28_IRQ_ALL);
  }

  rf_switch_idle();
}
#endif
#endif

void E28_Radio_Loop(void)
{
  E28_Port_Bind();

  if (!E28_Radio_Config())
  {
    config_ok = false;
    for (;;) { E28_Port_Delay(1000); }
  }
  config_ok = true;

#if E28_ROLE_TRANSMITTER
  {
    uint8_t packet[LINK_HEADER_LEN + AUDIO_ENCODED_LEN];
    uint8_t rx_packet[E28_MAX_PAYLOAD];
    uint8_t rx_packet_len = 0U;
    uint8_t discard[AUDIO_ENCODED_LEN];
    uint8_t seq = 0U;
    uint8_t telem_seq = 0U;
    uint8_t expected_seq = 0U;
    bool    have_expected = false;
    bool    listening = false;
    uint32_t listening_since = 0U;

    for (;;)
    {
#if RADIO_TEST_LOCKUP_S > 0U
      radio_test_lockup();
#endif
      if (radio_locked_up())
      {
        listening = false;
        if (!radio_recover())
        {
          E28_Port_Delay(RADIO_RECOVER_RETRY_MS);
          continue;
        }
      }

      /* ---- Telemetry first, always ----
         Telemetry outranks voice: a cell temperature or state-of-charge
         warning matters more than 10 ms of speech, and losing one voice frame
         in a burst is barely audible. Checked before the keying branch so it
         goes out whether or not the driver is talking -- telemetry must not
         depend on someone holding a button.

         Airtime is not the reason for the ordering. Voice occupies under 8%
         of the channel, so both fit comfortably; this is about latency. */
      {
        uint8_t telem[LINK_HEADER_LEN + LINK_MAX_OTA_PAYLOAD];
        uint8_t telem_len = 0U;

        if (RS485_GetPayload(&telem[LINK_HEADER_LEN], &telem_len, 0U) &&
            (telem_len > 0U))
        {
          /* Pack whatever else is already waiting into the same packet.
             Every transmission costs a fixed overhead -- packet params, the
             SPI buffer write, the TX itself, waiting for TxDone, and switching
             back to receive -- and on a half-duplex link the board is deaf for
             all of it. Four small packets therefore cost roughly four times
             the airtime and four times the missed voice frames of one large
             one carrying the same data.

             Records are self-delimiting and the receiver splits them by
             walking their headers, so concatenating payloads needs no
             separator. Only whole payloads are added: each already contains
             whole records, and splitting one would desynchronise the far end. */
          for (;;)
          {
            uint8_t extra_len = 0U;
            uint8_t room = (uint8_t)(LINK_MAX_OTA_PAYLOAD - telem_len);

            if (room < 16U)               /* no room for even a short record */
            {
              break;
            }

            uint8_t next_len = RS485_PeekLen();

            if ((next_len == 0U) || (next_len > room))
            {
              break;                      /* nothing waiting, or it will not fit */
            }

            if (!RS485_GetPayload(&telem[LINK_HEADER_LEN + telem_len],
                                  &extra_len, 0U) || (extra_len == 0U))
            {
              break;
            }

            telem_len = (uint8_t)(telem_len + extra_len);
            telem_aggregated++;
          }

          if (listening)
          {
            rf_switch_idle();
            listening = false;
          }

          telem[0] = LINK_VER_TYPE(LINK_PROTO_VERSION, LINK_PKT_TELEM_NORMAL);
          telem[1] = telem_seq;
          telem[2] = telem_len;
          telem[3] = Ptt_IsOpen() ? LINK_FLAG_PTT_ACTIVE : 0x00U;

          if (radio_send_blocking(telem, (uint8_t)(LINK_HEADER_LEN + telem_len), 50U))
          {
            telem_sent++;
          }
          telem_seq++;

          /* Round-trip once more rather than falling through to audio: any
             further telemetry that arrived meanwhile should go first too. */
          continue;
        }
      }

      if (Ptt_IsTransmitting())
      {
        /* ---- Mic open: talk, do not listen ----
           A half-duplex radio on one antenna cannot do both, and trying to
           interleave them cost roughly a third of all packets in testing.
           Keying makes that contention disappear instead. */
        if (listening)
        {
          rf_switch_idle();
          listening = false;
        }

        /* Short wait rather than a full frame period: the loop has to come
           back to the telemetry check promptly, and blocking here for 20 ms
           would cap telemetry at 50 packets/s even when the queue is full.
           Timing out costs nothing -- the next pass picks the frame up. */
        if (!Audio_GetEncodedFrame(&packet[LINK_HEADER_LEN], 4U))
        {
          continue;
        }

        packet[0] = LINK_VER_TYPE(LINK_PROTO_VERSION, LINK_PKT_AUDIO);
        packet[1] = seq;
        packet[2] = AUDIO_ENCODED_LEN;
        packet[3] = Ptt_IsOpen() ? LINK_FLAG_PTT_ACTIVE : 0x00U;

        if (radio_send_blocking(packet, sizeof(packet), 50U))
        {
          audio_sent++;
        }
        seq++;

#if RADIO_LISTEN_EVERY_FRAMES > 0U
        /* Periodically give up one frame to listen, so a control message can
           always get through even mid-transmission. */
        if ((seq % RADIO_LISTEN_EVERY_FRAMES) == 0U)
        {
          radio_listen_window(RADIO_LISTEN_WINDOW_MS);
          listening = false;      /* the window left the radio idle */
        }
#endif
      }
      else
      {
        /* ---- Mic closed: listen ----
           Captured audio is discarded rather than queued. Sending it later
           would play stale speech at the far end, and letting the queue back
           up would just make the first frame after keying be 20 ms old. */
        while (Audio_GetEncodedFrame(discard, 0U))
        {
          audio_yielded++;
        }

        if (!listening)
        {
          rx_armed        = E28_Radio_StartRx();
          listening       = true;
          listening_since = E28_Port_Now();
        }

        /* ONE packet per pass, deliberately not a loop.
           Looping here meant that while the other station transmitted
           continuously -- 100 voice frames a second -- a packet was always
           waiting, so this never returned to the top of the outer loop. The
           telemetry check lives up there, so telemetry stopped being sent
           entirely and its queue overflowed.

           Handling one packet and falling back out costs a queue poll per
           packet, which is nothing, and guarantees telemetry is looked at
           between every received frame. No notification is lost by leaving:
           WaitDio1 does not clear on entry, so a packet that arrived while we
           were busy still has its flag set on the next pass. */
        if (E28_Port_WaitDio1(20U))
        {
          last_irq = radio_get_irq();

          if (radio_rx_ok(last_irq))
          {
            radio_read_packet();

            if (E28_Radio_GetRxPacket(rx_packet, &rx_packet_len, sizeof(rx_packet)))
            {
              if ((rx_packet_len >= LINK_HEADER_LEN) &&
                  (LINK_GET_TYPE(rx_packet[0]) == LINK_PKT_AUDIO))
              {
                if (have_expected && (rx_packet[1] != expected_seq))
                {
                  seq_gaps++;
                }
                expected_seq  = (uint8_t)(rx_packet[1] + 1U);
                have_expected = true;
              }

              handle_rx_packet(rx_packet, rx_packet_len);
            }
          }
          if (last_irq & E28_IRQ_CRC_ERROR)
          {
            crc_error_count++;
          }

          (void)radio_clear_irq(E28_IRQ_ALL);

          /* Single receive: one packet, good or bad, ends it. The next pass
             arms it again -- after the telemetry check, so that a waiting
             record goes out first and the receiver isn't armed for nothing. */
          listening = false;
        }
        else if ((E28_Port_Now() - listening_since) > RADIO_RX_IDLE_MS)
        {
          rx_rearms++;
          listening = false;
        }
      }
    }
  }
#else
  /* An RTOS build in the receive role is not a configuration we use; the base
     station is bare metal. Park rather than pretend. */
  for (;;) { E28_Port_Delay(1000); }
#endif
}

#else   /* ---------------- bare metal relay ---------------- */

/* Set to 1 to make the base station bounce packets straight back over the
   air, ignoring USB. Useful for isolating a radio problem from a PC problem:
   with this on, the car board hears itself with the PC out of the picture. */
#ifndef RELAY_ECHO_TO_AIR
#define RELAY_ECHO_TO_AIR       0
#endif

/* Status report to the PC, so the app can show link health even when nobody
   is talking. Also gives the USB path something to carry during bring-up. */
#define RELAY_KEEPALIVE_MS      500U

/* Minimum time between the starts of two downlink transmissions.

   The PC does not deliver voice evenly. The app reads the sound card in
   whatever chunks the OS hands it (often 20 ms or more) and sends every frame
   it has at once, so frames reach the relay in bursts, and the relay used to
   put them on air back to back -- deaf to the car for the whole burst.

   That collided with how the car board works. Its radio task sleeps in
   receive and wakes when a pit packet arrives; queued telemetry goes out on
   that same wake-up, i.e. right after the pit's packet ends -- exactly when
   the relay was already sending the next frame of the burst. Both packets
   were lost every time: measured with telemetry + pit PTT, the car received
   52 of 100 voice frames/s and the pit 4 of 50 telemetry packets/s, with zero
   CRC errors and zero send failures on either board.

   Spacing the frames re-creates the gap the car's reply needs. 9 ms keeps the
   relay slightly faster than the 100 frames/s it must carry, so a burst
   drains instead of piling up; the tick is 1 ms, so the real gap is 8-9 ms,
   against ~1.5 ms for the car's telemetry upload plus airtime. */
#ifndef RELAY_DOWNLINK_GAP_MS
#define RELAY_DOWNLINK_GAP_MS   9U
#endif

typedef enum
{
  RELAY_LISTENING = 0,   /*!< armed for receive                     */
  RELAY_SENDING          /*!< transmitting, waiting for TxDone      */
} RelayState_t;

static RelayState_t relay_state;
static uint32_t     relay_last_activity;
static uint32_t     relay_last_keepalive;
static uint32_t     relay_last_downlink;
static uint8_t      relay_packet[E28_MAX_PAYLOAD];
static uint8_t      relay_packet_len;

bool E28_Radio_RelayInit(void)
{
  E28_Port_Bind();

  config_ok = E28_Radio_Config();
  if (!config_ok)
  {
    return false;
  }

  rx_armed             = E28_Radio_StartRx();
  relay_state          = RELAY_LISTENING;
  relay_last_activity  = E28_Port_Now();
  relay_last_keepalive = E28_Port_Now();

  return rx_armed;
}

/**
  * @brief Tell the PC how the radio link is doing.
  *
  * Sent on a timer rather than on demand so the app can distinguish "the link
  * is quiet" from "the relay has died" -- those look identical if the only
  * traffic is voice.
  */
static void relay_send_keepalive(void)
{
  uint8_t pkt[LINK_HEADER_LEN + 8U];

  pkt[0] = LINK_VER_TYPE(LINK_PROTO_VERSION, LINK_PKT_CONTROL);
  pkt[1] = 0U;                       /* control messages are not sequenced */
  pkt[2] = 8U;
  pkt[3] = 0U;

  pkt[LINK_HEADER_LEN + 0U] = (uint8_t)LINK_CTRL_LINK_STATS;
  pkt[LINK_HEADER_LEN + 1U] = (uint8_t)last_rssi;
  pkt[LINK_HEADER_LEN + 2U] = (uint8_t)(rx_count >> 8);
  pkt[LINK_HEADER_LEN + 3U] = (uint8_t)(rx_count);
  pkt[LINK_HEADER_LEN + 4U] = (uint8_t)(crc_error_count >> 8);
  pkt[LINK_HEADER_LEN + 5U] = (uint8_t)(crc_error_count);
  pkt[LINK_HEADER_LEN + 6U] = (uint8_t)(usb_backpressure);
  pkt[LINK_HEADER_LEN + 7U] = rx_armed ? 1U : 0U;

  (void)UsbLink_SendPacket(pkt, (uint8_t)sizeof(pkt));
}

void E28_Radio_RelayPoll(void)
{
  if (!config_ok)
  {
    return;
  }

#if RADIO_TEST_LOCKUP_S > 0U
  radio_test_lockup();
#endif
  if (radio_locked_up())
  {
    /* Not on every pass: an attempt blocks for 50 ms or more, and USB has to
       keep running meanwhile. */
    static uint32_t last_attempt;

    rx_armed = false;
    if ((E28_Port_Now() - last_attempt) >= RADIO_RECOVER_RETRY_MS)
    {
      last_attempt = E28_Port_Now();
      if (radio_recover())
      {
        rx_armed            = E28_Radio_StartRx();
        relay_state         = RELAY_LISTENING;
        relay_last_activity = E28_Port_Now();
      }
    }
    return;
  }

  /* ---- Radio events ---- */
  if (E28_Port_Dio1Pending())
  {
    last_irq = radio_get_irq();
    (void)radio_clear_irq(E28_IRQ_ALL);
    relay_last_activity = E28_Port_Now();

    switch (relay_state)
    {
      case RELAY_LISTENING:
        if (radio_rx_ok(last_irq))
        {
          radio_read_packet();

          if (E28_Radio_GetRxPacket(relay_packet, &relay_packet_len,
                                    sizeof(relay_packet)) &&
              (relay_packet_len > 0U))
          {
            echo_rx_count++;

            /* Forward to the PC verbatim. The relay never inspects a payload
               -- its job is to move packets, not understand them. */
            if (UsbLink_SendPacket(relay_packet, relay_packet_len))
            {
              usb_forwarded++;
            }
            else
            {
              usb_backpressure++;
            }

#if RELAY_ECHO_TO_AIR
            if (E28_Radio_Send(relay_packet, relay_packet_len))
            {
              relay_state = RELAY_SENDING;
              break;
            }
#endif
          }

          rx_armed = E28_Radio_StartRx();
        }
        else
        {
          if (last_irq & E28_IRQ_CRC_ERROR)
          {
            crc_error_count++;
          }
          rx_armed = E28_Radio_StartRx();
        }
        break;

      case RELAY_SENDING:
      default:
        /* Only TxDone or the radio's own timeout ends a transmission. Any
           other edge used to end it too, switching the RF path to idle while
           the packet was still going out (see radio_send_impl). Ignore it and
           keep waiting; the idle watchdog below still catches a
           transmission that never finishes. */
        if ((last_irq & (E28_IRQ_TX_DONE | E28_IRQ_RX_TX_TIMEOUT)) == 0U)
        {
          tx_wrong_irq++;
          break;
        }
        rf_switch_idle();
        rx_armed    = E28_Radio_StartRx();
        relay_state = RELAY_LISTENING;
        break;
    }

    return;   /* one event per poll keeps USB serviced between them */
  }

  /* ---- Downlink: anything the PC sent goes out over the air ---- */
  if ((relay_state == RELAY_LISTENING) &&
      ((E28_Port_Now() - relay_last_downlink) < RELAY_DOWNLINK_GAP_MS))
  {
    /* Too soon after the last one: stay listening. Any waiting frame stays
       in the USB link's queue, so nothing is lost -- usb.rx_overflow would
       show it if that queue ever ran out. */
  }
  else if (relay_state == RELAY_LISTENING)
  {
    uint8_t  down[E28_MAX_PAYLOAD];
    uint8_t  down_len = 0U;

    if (UsbLink_GetPacket(down, &down_len, sizeof(down)) && (down_len > 0U))
    {
      relay_last_downlink = E28_Port_Now();
      if (E28_Radio_Send(down, down_len))
      {
        air_from_usb++;
        relay_state         = RELAY_SENDING;
        relay_last_activity = E28_Port_Now();
      }
      else
      {
        rx_armed = E28_Radio_StartRx();
      }
      return;
    }
  }

  /* ---- Housekeeping ---- */
  if ((E28_Port_Now() - relay_last_keepalive) >= RELAY_KEEPALIVE_MS)
  {
    relay_last_keepalive = E28_Port_Now();
    relay_send_keepalive();
  }

  if ((E28_Port_Now() - relay_last_activity) > RADIO_RX_IDLE_MS)
  {
    /* Nothing for a while. Read the radio's own flags in case an interrupt
       was never delivered, then re-arm. A bare-metal state machine has no
       supervisor, so it has to check on itself. */
    rx_rearms++;
    if (relay_state == RELAY_SENDING)
    {
      radio_fault = true;       /* a transmission never ended: reset it */
    }
    last_irq = radio_get_irq();
    (void)radio_clear_irq(E28_IRQ_ALL);

    rf_switch_idle();
    rx_armed            = E28_Radio_StartRx();
    relay_state         = RELAY_LISTENING;
    relay_last_activity = E28_Port_Now();
  }
}

uint32_t E28_Radio_GetUsbForwarded(void)   { return usb_forwarded; }
uint32_t E28_Radio_GetAirFromUsb(void)     { return air_from_usb; }
uint32_t E28_Radio_GetUsbBackpressure(void){ return usb_backpressure; }

#endif  /* E28_USE_RTOS */