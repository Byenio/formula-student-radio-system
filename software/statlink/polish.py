"""
polish.py -- Polish copies of the charts, for the thesis (ROADMAP 3h).

plot_matrix.save() draws every chart twice: <name>.png/.svg in English and
<name>_pl.png/.svg in Polish. The Polish one is the same figure with its texts
looked up here and decimal commas, so the data can't differ. A text that is
missing here is printed and no Polish file is written.
"""
import re
from functools import partial

from matplotlib.text import Text
from matplotlib.ticker import Formatter, FuncFormatter

# Whole texts. Scenario names etc. inside longer texts are handled by RULES.
TEXTS = {
    # scenarios, flows, tasks
    "S1 idle": "S1 bez transmisji",
    "S2 driver PTT": "S2 kierowca mówi",
    "S3 pit PTT": "S3 inżynier mówi",
    "S4 telemetry": "S4 telemetria",
    "S5 telemetry + driver PTT": "S5 telemetria + kierowca mówi",
    "S6 telemetry + pit PTT": "S6 telemetria + inżynier mówi",
    "Telemetry + driver voice (S5)": "Telemetria + głos kierowcy (S5)",
    "Telemetry, pit speaking (S6)": "Telemetria, inżynier mówi (S6)",
    "driver → pit": "kierowca → inżynier",
    "pit → driver": "inżynier → kierowca",
    "telemetry": "telemetria",
    "driver voice": "głos kierowcy",
    "both": "oba",
    "GFSK 1 Mb/s": "GFSK 1 Mb/s",
    "FLRC 650 kb/s": "FLRC 650 kb/s",
    "GFSK, S5": "GFSK, S5", "GFSK, S6": "GFSK, S6",
    "FLRC, S5": "FLRC, S5", "FLRC, S6": "FLRC, S6",
    "RS-485": "RS-485", "audio": "dźwięk", "stats": "statystyki",
    "radio": "radio", "other": "inne",
    "lost": "utracony", "received": "odebrany",

    "car → pit": "pojazd → pit", "pit → car": "pit → pojazd",
    "S2 driver voice": "S2 głos kierowcy", "S3 pit voice": "S3 głos inżyniera",
    "S5 telemetry + driver voice": "S5 telemetria + głos kierowcy",
    "S6 pit voice": "S6 głos inżyniera", "S6 telemetry": "S6 telemetria",
    "Pit: voice": "Pit: głos", "Car: telemetry": "Pojazd: telemetria",
    "Driver voice": "Głos kierowcy", "Telemetry": "Telemetria",

    # plot_matrix
    "Master CPU load by task": "Obciążenie procesora urządzenia nadrzędnego według zadań",
    "CPU time, % of 170 MHz (steady state, mean)":
        "czas procesora, % przy 170 MHz (stan ustalony, średnia)",
    "Packets delivered, by direction": "Dostarczone pakiety według kierunku",
    "not run": "nie mierzono",
    "original": "pierwotnie", "length fix": "poprawna długość",
    "paced": "odstępy", "car build": "wersja na pojazd",
    "Car → pit: packets received per second (slave; master sends 50 telemetry/s)":
        "Pojazd → pit: pakiety odebrane na sekundę (wysyłane: 50 pakietów telemetrii/s)",
    "Pit → car: packets received per second (master; slave sends 100 voice/s)":
        "Pit → pojazd: pakiety odebrane na sekundę (wysyłane: 100 pakietów głosu/s)",
    "time since start of run, s  (PTT on throughout)":
        "czas od początku pomiaru, s  (PTT włączony przez cały czas)",
    "time since start of run, s  (PTT keyed at ~10 s)":
        "czas od początku pomiaru, s  (PTT włączony po ok. 10 s)",

    # final_matrix, phy_compare, session_loss
    "Packets lost on the air, final build (%)": "Pakiety utracone w transmisji radiowej, wersja końcowa (%)",
    "Packets lost on the air (%)": "Pakiety utracone w transmisji radiowej (%)",
    "Time the master is sending (%)": "Czas nadawania urządzenia nadrzędnego (%)",
    "damaged packets in 10 s": "uszkodzone pakiety w 10 s",
    "packets lost in 10 s (%)": "utracone pakiety w 10 s (%)",
    "slave SPI 1.5 MHz (before)": "SPI 1.5 MHz (przed zmianą)",
    "slave SPI 6 MHz (after)": "SPI 6 MHz (po zmianie)",
    "Packets lost per 90 s run, same slave firmware (%)":
        "Pakiety utracone w pomiarach po 90 s, to samo oprogramowanie (%)",

    # sections, memmap
    "Master, 170 MHz": "Urządzenie nadrzędne, 170 MHz",
    "Slave, 96 MHz": "Urządzenie podrzędne, 96 MHz",
    "10 ms audio frame": "ramka dźwięku 10 ms",
    "mean": "średnia",
    "longest (value shown, µs)": "najdłuższy czas (podana wartość, µs)",
    "ADC interrupt → audio task": "przerwanie ADC → zadanie dźwięku",
    "µ-law decode + upsampling": "dekodowanie µ-law + nadpróbkowanie",
    "FIR + µ-law encode": "filtr FIR + kodowanie µ-law",
    "whole audio frame": "cała ramka dźwięku",
    "RS-485 parsing": "analiza danych z RS-485",
    "SPI upload + TX command": "zapis przez SPI + rozkaz nadania",
    "TX start → TxDone (waiting)": "nadawanie pakietu (oczekiwanie)",
    "stats report": "raport statystyk",
    "USB stack": "stos USB",
    "USB frames": "ramki USB",
    "radio relay": "przekazywanie radio–USB",
    "whole main-loop pass": "cały obieg pętli głównej",
    "firmware": "oprogramowanie układowe",
    "added by the stats layer": "dodane przez statystyki",
    "reserved space": "zarezerwowane miejsce",
    "KB": "KB",
    "Stats layer": "statystyki", "FreeRTOS heap": "sterta FreeRTOS",
    "USB memory pool": "pamięć stosu USB", "Main stack + C heap": "stos główny + sterta C",
    "Text strings": "napisy", "Radio": "radio", "Audio + PTT": "dźwięk + PTT",
    "CAN": "CAN", "Fault handling": "obsługa błędów",
    "USB stack (USBX)": "stos USB (USBX)", "FreeRTOS": "FreeRTOS",
    "ST HAL": "ST HAL", "Start-up, main, interrupts": "start, main, przerwania",
    "C library": "biblioteka C", "Other": "inne",

    # latency, latency_budget
    "delay, ms": "opóźnienie, ms",
    "delay, ms (dots: snaps, line: median)":
        "opóźnienie, ms (punkty: pojedyncze dźwięki, linia: mediana)",
    "measured, mean and range": "pomiar: średnia i zakres",
    "both radio boards and the air": "oba urządzenia i transmisja",
    "PC app": "aplikacja na PC",
    "PC sound card": "karta dźwiękowa PC",
    "not explained": "niewyjaśnione",
    "driver → pit, GFSK\nPTT held": "kierowca → inżynier, GFSK\nPTT wciśnięty stale",
    "driver → pit, GFSK\nre-keyed": "kierowca → inżynier, GFSK\nPTT wciskany ponownie",
    "driver → pit, FLRC\nre-keyed": "kierowca → inżynier, FLRC\nPTT wciskany ponownie",
    "pit → driver, GFSK\nre-keyed": "inżynier → kierowca, GFSK\nPTT wciskany ponownie",
    "pit → driver, FLRC\nre-keyed": "inżynier → kierowca, FLRC\nPTT wciskany ponownie",

    # air_timeline
    "Before pacing: the second voice frame and the telemetry packet overlap":
        "Bez odstępów: drugi pakiet głosowy nakłada się na telemetrię",
    "Paced: telemetry fits between two voice frames":
        "Z odstępami: telemetria mieści się między pakietami głosowymi",
    "time, ms (model from measured durations)": "czas, ms (model z użyciem zmierzonych czasów)",

    # airtime
    "Time on air per packet, ms": "Czas transmisji pakietu, ms",
    "Share of time on air, %": "Udział czasu transmisji, %",
    "race fit": "na\nzawody",
    "bare\nantenna": "bez\ntłumika",
    "full\npower": "pełna\nmoc",
    "below 10 dBm:\nno airtime limit": "poniżej 10 dBm:\nbez limitu czasu",
    "medium utilisation\nover 10 %": "wykorzystanie medium\npowyżej 10 %",
    "over 20 dBm": "powyżej 20 dBm",
    "density limit:\nFLRC 10.0 dBm\nGFSK 11.5 dBm":
        "limit gęstości\nwidmowej mocy:\nFLRC 10.0 dBm\nGFSK 11.5 dBm",
    "radiated power, dBm e.i.r.p.": "moc promieniowana, dBm e.i.r.p.",
    "time on air, %": "udział czasu transmisji, %",

    # audio_response
    "Driver → pit: microphone input to codec": "Kierowca → inżynier: od wejścia mikrofonu do kodeka",
    "Pit → driver: decoded samples to headset output":
        "Inżynier → kierowca: od zdekodowanych próbek do wyjścia słuchawkowego",
    "gain, dB": "wzmocnienie, dB",
    "frequency, Hz": "częstotliwość, Hz",
    "comes out\nfolded to\n8 kHz − f": "aliasing:\nsłyszalne\njako 8 kHz − f",
    "mic preamp and low-pass (analogue)": "przedwzmacniacz i filtr dolnoprzepustowy (analogowe)",
    "FIR before decimation": "filtr FIR przed decymacją",
    "300 Hz high-pass": "filtr górnoprzepustowy 300 Hz",
    "whole path": "cały tor",
    "FIR + high-pass, firmware code run on a PC":
        "FIR + górnoprzepustowy, kod urządzenia uruchomiony na PC",
    "telephone band 300–3400 Hz": "pasmo telefoniczne 300–3400 Hz",
    "copies of the voice\n(images) above 4 kHz": "powielone widmo głosu\npowyżej 4 kHz",
    "DAC hold at 8 kHz": "podtrzymanie DAC przy 8 kHz",
    "speaker low-pass (analogue)": "filtr dolnoprzepustowy wyjścia (analogowy)",
    "output capacitor into 32 Ω": "kondensator wyjściowy i 32 Ω",

    # buzz
    "Noise on the driver's mic input while transmitting, mV peak-to-peak":
        "Zakłócenia na wejściu mikrofonu podczas nadawania, mV między szczytami",
    "TX setting of the radio chip, dBm (the car uses -18)":
        "ustawiona moc układu radiowego, dBm (na pojeździe -18)",
    "not transmitting: 24 mV (another run)": "bez nadawania: 24 mV (inny pomiar)",

    # codecs
    "Voice, share of time on air, %": "Głos, udział czasu transmisji, %",
    "Codec delay, ms": "Opóźnienie kodeka, ms",
    "Frame": "ramka", "Codec lag": "algorytm",
    "CPU, both directions, %": "Procesor, oba kierunki, %",
    "RAM, KB": "RAM, KB",
    "(Slowest frame)": "(najwolniejsza ramka)",
    "Encode": "kodowanie", "Decode": "dekodowanie", "State": "stan", "Stack": "stos",
    "µ-law": "µ-law",
    "µ-law, silence (now)": "µ-law, cisza (obecnie)",
    "µ-law, Appendix I": "µ-law, Appendix I",
    "single packets": "pojedyncze pakiety",
    "voice lost, %": "utracony głos, %",
    "PESQ (MOS-LQO)": "PESQ (MOS-LQO)", "ESTOI": "ESTOI",
    "tone level, dB below a full ADC": "poziom tonu, dB względem pełnego zakresu ADC",
    "signal to noise, dB": "stosunek sygnału do szumu, dB",
    "theory, ideal µ-law": "teoria, idealny µ-law",
    "our µ-law code alone": "sam kod µ-law",
    "whole digital path (12-bit ADC and DAC, filters)":
        "cały tor cyfrowy (12-bitowe ADC i DAC, filtry)",

    # link_budget
    "signal level, dBm": "poziom sygnału, dBm",
    "distance, m": "odległość, m",
    "margin, dB": "zapas, dB",
    "0 dB = 1 % packet loss": "0 dB = 1 % utraconych pakietów",
    "15 dB kept for fading": "15 dB na zaniki",
    "GFSK 1 Mb/s, free space, n = 2": "GFSK 1 Mb/s, wolna przestrzeń, n = 2",
    "GFSK 1 Mb/s, near ground, n = 3": "GFSK 1 Mb/s, blisko ziemi, n = 3",
    "FLRC 650 kb/s, free space, n = 2": "FLRC 650 kb/s, wolna przestrzeń, n = 2",
    "FLRC 650 kb/s, near ground, n = 3": "FLRC 650 kb/s, blisko ziemi, n = 3",

    "SX1281 output": "wyjście SX1281", "power amplifier": "wzmacniacz mocy",
    "attenuator, sender": "tłumik, nadajnik", "antenna, sender": "antena, nadajnik",
    "antenna, receiver": "antena, odbiornik", "attenuator, receiver": "tłumik, odbiornik",
    "level at the receiver": "poziom na wejściu odbiornika",
    "margin, GFSK 1 Mb/s": "zapas, GFSK 1 Mb/s",
    "margin, FLRC 650 kb/s": "zapas, FLRC 650 kb/s",

    # sweep
    "SX1281 power setting, dBm": "ustawiona moc SX1281, dBm",
    "received level, dBm (median)": "poziom odebranego sygnału, dBm (mediana)",
    "slave position 1": "położenie 1",
    "position 2, weaker signal": "położenie 2, słabszy sygnał",
    "position 3, stronger signal": "położenie 3, silniejszy sygnał",
    "1 dB per 1 dB": "1 dB na 1 dB",

    # telem_load
    "records/s": "rekordy/s",
    "voice packets/s": "pakiety głosowe/s",
    "sent by the sim": "wysłane przez symulator",
    "received by the PC": "odebrane przez PC",
    "time, s (burst + driver PTT)": "czas, s (zwiększony ruch telemetrii + kierowca mówi)",

    # walk_results
    "clear": "otwarta przestrzeń", "small hill": "małe wzniesienie",
    "hill and fences": "wzniesienie i ogrodzenia",
    "distance (m)": "odległość (m)",
    "packets lost (%)": "utracone pakiety (%)",
    "Antennas about 10 cm above the ground": "Anteny ok. 10 cm nad ziemią",
    "Antennas about 50 cm above the ground": "Anteny ok. 50 cm nad ziemią",
    "another spot, with a (nearly) clear view": "inne miejsce, (prawie) bez przeszkód",
    "median level of the packets that arrived (dBm), weaker to the right":
        "mediana poziomu odebranych pakietów (dBm), słabszy sygnał po prawej",
    "2.0 s: nothing,\nnot even a\ndamaged packet":
        "2.0 s: żadnego\npakietu, nawet\nuszkodzonego",
    "time in the run (s)": "czas pomiaru (s)",
    "GFSK, 80 m, packets in every 0.1 s (10 are sent)":
        "GFSK, 80 m, pakiety w każdym 0.1 s (wysyłanych jest 10)",
    "arrived damaged": "odebrany z błędem",
}

# (pattern, replacement): for texts with numbers in them, first full match wins
RULES = [
    (r"(\d+ mV|\d\d:\d\d|(?:Opus|Codec2) [\w .,]+|[+\-\d.]+ dB  \(e\.i\.r\.p\. .*\))", r"\1"),
    (r"((?:µ-law|Opus) .*?)low-delay(.*)", r"\1małe opóźnienie\2"),
    (r"µ-law, (\d+ ms)( \(now\))?",
     lambda m: f"µ-law, {m[1]}" + (" (obecnie)" if m[2] else "")),
    (r"free space, (\d+ m)", r"wolna przestrzeń, \1"),
    (r"bursts, (\d+) ms on average", r"serie, średnio \1 ms"),
    (r"(Master|Slave) (flash|RAM): (.*) of (.*)",
     lambda m: f"{'Nadrzędne' if m[1] == 'Master' else 'Podrzędne'}, "
               f"{m[2]}: {m[3]} z {m[4]}"),
    (r"(\S+ dB) above (.*)", r"\1 powyżej \2"),
    (r"farthest apart on a 1 km lap: (\d+ m)", r"największa odległość na torze 1 km: \1"),
]

NUMERIC = re.compile(r"[\s\d.,%+\-−–…≥≤<>~±×/()dBmsµkHz$\\{}^]*|\$.*\$")


def comma(s):
    sep = "{,}" if "$" in s else ","
    return re.sub(r"(?<=\d)\.(?=\d)", sep, s)


def translate(s, missing):
    if not s.strip():
        return s
    out = TEXTS.get(s)
    if out is None:
        for pat, rep in RULES:
            m = re.fullmatch(pat, s)
            if m:
                out = rep(m) if callable(rep) else m.expand(rep)
                break
    if out is None and (m := re.fullmatch(r"(.+?)(\n|  \()(.+?)(\)?)", s)):
        # two known texts: "name\nname" or "name  (name)"
        parts = [TEXTS.get(m[1]), TEXTS.get(m[3])]
        if None not in parts:
            out = parts[0] + m[2] + parts[1] + m[4]
    if out is None:
        if not NUMERIC.fullmatch(s):
            missing.append(s)
        out = s
    return comma(out)


class PolishFormatter(Formatter):
    """The axis's own formatter, with decimal commas."""

    def __init__(self, inner):
        self.inner = inner

    def __call__(self, x, pos=None):
        return comma(self.inner(x, pos))

    def format_ticks(self, values):
        return [comma(s) for s in self.inner.format_ticks(values)]

    def set_locs(self, locs):
        self.inner.set_locs(locs)

    def get_offset(self):
        return comma(self.inner.get_offset())


def to_polish(fig):
    """Translates the figure in place. Returns the texts it had no Polish for."""
    missing, done = [], set()
    for ax in fig.axes:
        for axis in (ax.xaxis, ax.yaxis):
            f = axis.get_major_formatter()
            if id(f) in done:                   # shared axes share it
                continue
            done.add(id(f))
            if isinstance(f, FuncFormatter) and isinstance(f.func, partial):
                names = f.func.args[0]          # set_ticks(..., labels): {position: label}
                for x, s in names.items():
                    names[x] = translate(s, missing)
            else:
                locator = axis.get_major_locator()
                axis.set_major_formatter(PolishFormatter(f))
                axis.set_major_locator(locator)
    ticks = {id(t) for ax in fig.axes for axis in (ax.xaxis, ax.yaxis)
             for k in (*axis.get_major_ticks(), *axis.get_minor_ticks())
             for t in (k.label1, k.label2)}
    for t in fig.findobj(Text):
        if id(t) not in ticks and t.get_text():
            t.set_text(translate(t.get_text(), missing))
    return missing
