/* 6 s of real speech, 8 kHz signed 16-bit: raw/hts1.raw from the Codec2
   sources. Stays out of git; the build takes it from the pinned download. */
    .section .rodata.speech, "a"
    .align 2
    .global speech_start
    .global speech_end
speech_start:
    .incbin SPEECH_FILE
speech_end:
