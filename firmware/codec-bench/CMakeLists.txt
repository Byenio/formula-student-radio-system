# ==============================================================================
#  SW06 driver's radio -- codec bench (runs on the master board)
#
#  Measures CPU, stack and RAM of the candidate voice codecs on the real chip:
#  the STM32G491 at the master's clock and flash settings, with the master's
#  toolchain file, start-up code, linker script and optimisation levels. It is a
#  separate project so that the radio firmware does not change for it.
#
#      cmake --preset RelWithDebInfo && cmake --build --preset RelWithDebInfo
#
#  Builds:
#      codec-bench        every codec in one image: flash this one
#      size_<variant>     never flashed; one codec each, so that the difference
#                         to size_none is what that codec costs in flash
#      codec-bench-qemu   the same bench for QEMU's Cortex-M4 (netduinoplus2),
#                         to catch crashes before flashing. No cycle counts.
#
#  The codec sources are downloaded once into build/_deps, pinned by SHA-256.
# ==============================================================================

cmake_minimum_required(VERSION 3.22)

if(NOT CMAKE_TOOLCHAIN_FILE)
    message(FATAL_ERROR "No toolchain file. Configure through a preset, e.g. "
            "`cmake --preset RelWithDebInfo`.")
endif()

project(codec-bench C ASM)

set(CMAKE_C_STANDARD 11)

# Same levels as firmware/master/CMakeLists.txt.
set(CMAKE_C_FLAGS_DEBUG             "-Og -g3")
set(CMAKE_C_FLAGS_RELWITHDEBINFO    "-O2 -g3")
set(CMAKE_C_FLAGS_MINSIZEREL        "-Os -g3")
set(CMAKE_ASM_FLAGS_DEBUG           "-g3")
set(CMAKE_ASM_FLAGS_RELWITHDEBINFO  "-g3")
set(CMAKE_ASM_FLAGS_MINSIZEREL      "-g3")

set(FW_OPT_OVERRIDE "" CACHE STRING "Override optimisation level, e.g. -O3")
if(FW_OPT_OVERRIDE)
    message(WARNING "Optimisation overridden to ${FW_OPT_OVERRIDE}")
    add_compile_options($<$<COMPILE_LANGUAGE:C>:${FW_OPT_OVERRIDE}>)
endif()

add_compile_options(-ffunction-sections -fdata-sections -fno-common
                    -fmessage-length=0
                    $<$<COMPILE_LANGUAGE:C>:-fstack-usage>)

set(MASTER ${CMAKE_SOURCE_DIR}/../master)
set(HAL    ${MASTER}/Drivers/STM32G4xx_HAL_Driver)

# --- Third-party sources ------------------------------------------------------
include(FetchContent)
if(POLICY CMP0135)
    cmake_policy(SET CMP0135 NEW)       # unpacked files get the time of unpacking
endif()
set(FETCHCONTENT_BASE_DIR ${CMAKE_SOURCE_DIR}/build/_deps)
# SOURCE_SUBDIR names a directory without a CMakeLists.txt on purpose: only
# download and unpack, never run the libraries' own build files.
FetchContent_Declare(opus
        URL      https://downloads.xiph.org/releases/opus/opus-1.6.tar.gz
        URL_HASH SHA256=b7637334527201fdfd6dd6a02e67aceffb0e5e60155bbd89175647a80301c92c
        SOURCE_SUBDIR none)
FetchContent_Declare(codec2
        URL      https://github.com/drowe67/codec2/archive/refs/tags/1.2.0.tar.gz
        URL_HASH SHA256=cbccae52b2c2ecc5d2757e407da567eb681241ff8dadce39d779a7219dbcf449
        SOURCE_SUBDIR none)
FetchContent_Declare(cmsisdsp
        URL      https://github.com/ARM-software/CMSIS-DSP/archive/refs/tags/v1.16.2.tar.gz
        URL_HASH SHA256=725c006d9120a71c462124c3becdae2600fa318d0a86b07150e236a6fc757fa6
        SOURCE_SUBDIR none)
FetchContent_MakeAvailable(opus codec2 cmsisdsp)

# --- Opus 1.6: fixed point, with its own Cortex-M4 DSP instructions -----------
# VAR_ARRAYS puts all scratch memory on the stack, so the stack figure is the
# whole of it. Hardening stays on, as in Opus's own default build.
set(OPUS_SRCS)
foreach(mk opus celt silk)
    file(READ ${opus_SOURCE_DIR}/${mk}_sources.mk text)
    string(REGEX MATCHALL "(src|celt|silk|silk/fixed)/[A-Za-z_0-9]+\\.c" files "${text}")
    foreach(f ${files})
        if(NOT f MATCHES "analysis\\.c|mlp|multistream|projection|mapping_matrix")
            list(APPEND OPUS_SRCS ${opus_SOURCE_DIR}/${f})
        endif()
    endforeach()
endforeach()
list(REMOVE_DUPLICATES OPUS_SRCS)

add_library(opus STATIC EXCLUDE_FROM_ALL ${OPUS_SRCS})
target_include_directories(opus
        PUBLIC  ${opus_SOURCE_DIR}/include
        PRIVATE ${opus_SOURCE_DIR} ${opus_SOURCE_DIR}/celt
                ${opus_SOURCE_DIR}/silk ${opus_SOURCE_DIR}/silk/fixed)
target_compile_definitions(opus PRIVATE
        OPUS_BUILD FIXED_POINT DISABLE_FLOAT_API VAR_ARRAYS ENABLE_HARDENING
        OVERRIDE_celt_fatal PACKAGE_VERSION="1.6" HAVE_LRINT HAVE_LRINTF
        OPUS_ARM_INLINE_ASM OPUS_ARM_INLINE_EDSP OPUS_ARM_INLINE_MEDIA)

# --- Codec2 1.2.0: single-precision float, CMSIS-DSP FFT ----------------------
# The configuration of Codec2's own STM32 port: __EMBEDDED__, FDV_ARM_MATH and
# -fsingle-precision-constant (the FPU has no doubles). Compiled into every
# target separately, because the enabled modes decide which tables are kept.
# Some files call malloc/free directly; all of it goes to the bench's arena.
set(C2 ${codec2_SOURCE_DIR}/src)
set(CB ${C2}/codebook)
set(GEN ${CMAKE_BINARY_DIR}/codebooks)
find_program(HOST_CC NAMES cc gcc clang REQUIRED)
file(MAKE_DIRECTORY ${GEN})
set(CODEC2_VERSION_MAJOR 1)
set(CODEC2_VERSION_MINOR 2)
set(CODEC2_VERSION_PATCH 0)
set(CODEC2_VERSION 1.2.0)
configure_file(${codec2_SOURCE_DIR}/cmake/version.h.in ${GEN}/codec2/version.h)
add_custom_command(OUTPUT ${GEN}/generate_codebook
        COMMAND ${HOST_CC} -O1 -w ${C2}/generate_codebook.c -o ${GEN}/generate_codebook -lm
        DEPENDS ${C2}/generate_codebook.c)
set(C2_SRCS)
foreach(f lpc nlp postfilter sine codec2 codec2_fft codec2_math_arm interp lsp
          mbest newamp1 phase quantise pack kiss_fft kiss_fftr)
    list(APPEND C2_SRCS ${C2}/${f}.c)
endforeach()
function(codebook out name)
    list(TRANSFORM ARGN PREPEND ${CB}/)
    list(TRANSFORM ARGN APPEND .txt)
    add_custom_command(OUTPUT ${GEN}/${out}.c
            COMMAND ${GEN}/generate_codebook ${name} ${ARGN} > ${GEN}/${out}.c
            DEPENDS ${GEN}/generate_codebook ${ARGN} VERBATIM)
    set(C2_SRCS ${C2_SRCS} ${GEN}/${out}.c PARENT_SCOPE)
endfunction()
codebook(codebook          lsp_cb  lsp1 lsp2 lsp3 lsp4 lsp5 lsp6 lsp7 lsp8 lsp9 lsp10)
codebook(codebookd         lsp_cbd dlsp1 dlsp2 dlsp3 dlsp4 dlsp5 dlsp6 dlsp7 dlsp8 dlsp9 dlsp10)
codebook(codebookjmv       lsp_cbjmv lspjmv1 lspjmv2 lspjmv3)
codebook(codebookge        ge_cb gecb)
codebook(codebooknewamp1   newamp1vq_cb train_120_1 train_120_2)
codebook(codebooknewamp1_energy newamp1_energy_cb newamp1_energy_q)
add_custom_target(codebooks DEPENDS ${C2_SRCS})

set(DSP ${cmsisdsp_SOURCE_DIR}/Source)
add_library(cmsisdsp STATIC EXCLUDE_FROM_ALL
        ${DSP}/BasicMathFunctions/arm_dot_prod_f32.c
        ${DSP}/BasicMathFunctions/arm_scale_f32.c
        ${DSP}/ComplexMathFunctions/arm_cmplx_dot_prod_f32.c
        ${DSP}/TransformFunctions/arm_cfft_f32.c
        ${DSP}/TransformFunctions/arm_cfft_radix8_f32.c
        ${DSP}/TransformFunctions/arm_bitreversal2.c
        ${DSP}/TransformFunctions/arm_cfft_init_f32.c
        ${DSP}/TransformFunctions/arm_rfft_fast_f32.c
        ${DSP}/TransformFunctions/arm_rfft_fast_init_f32.c
        ${DSP}/CommonTables/arm_common_tables.c
        ${DSP}/CommonTables/arm_const_structs.c)
# The generic real-FFT init keeps the tables of every length in flash. Codec2 only
# uses 512 points, so codecs.c supplies an init for that and this one is dropped.
set_source_files_properties(${DSP}/TransformFunctions/arm_rfft_fast_init_f32.c PROPERTIES
        COMPILE_DEFINITIONS "arm_rfft_fast_init_f32=arm_rfft_fast_init_any_f32")
target_include_directories(cmsisdsp SYSTEM PUBLIC
        ${cmsisdsp_SOURCE_DIR}/Include ${cmsisdsp_SOURCE_DIR}/PrivateInclude
        ${MASTER}/Drivers/CMSIS/Include)

# --- Bench --------------------------------------------------------------------
set(BUILD_INFO_DIR ${CMAKE_BINARY_DIR}/generated)
add_custom_target(build_info
        COMMAND ${CMAKE_COMMAND} -DOUT=${BUILD_INFO_DIR}/build_info.h
                -DSRC_DIR=${CMAKE_SOURCE_DIR} -DBUILD_TYPE=${CMAKE_BUILD_TYPE}
                -DOPT_OVERRIDE=${FW_OPT_OVERRIDE}
                -P ${MASTER}/cmake/build_info.cmake
        BYPRODUCTS ${BUILD_INFO_DIR}/build_info.h VERBATIM)

# bench_image(<target> [OPUS] [C2 <mode>...] [DEFS <define>...])
function(bench_image name)
    cmake_parse_arguments(A "OPUS" "" "C2;DEFS" ${ARGN})
    add_executable(${name}
            src/main.c src/codecs.c src/speech.S
            ${MASTER}/Core/Src/audio_codec.c
            ${MASTER}/Core/Src/system_stm32g4xx.c
            ${MASTER}/Core/Startup/startup_stm32g491cetx.s
            ${HAL}/Src/stm32g4xx_hal.c      ${HAL}/Src/stm32g4xx_hal_cortex.c
            ${HAL}/Src/stm32g4xx_hal_gpio.c ${HAL}/Src/stm32g4xx_hal_pwr_ex.c
            ${HAL}/Src/stm32g4xx_hal_rcc.c)
    add_dependencies(${name} build_info)
    target_include_directories(${name} PRIVATE
            src ${BUILD_INFO_DIR} ${MASTER}/Core/Inc
            ${HAL}/Inc ${MASTER}/Drivers/CMSIS/Device/ST/STM32G4xx/Include
            ${MASTER}/Drivers/CMSIS/Include)
    target_compile_definitions(${name} PRIVATE USE_HAL_DRIVER STM32G491xx ${A_DEFS})
    set_source_files_properties(src/main.c src/codecs.c PROPERTIES COMPILE_OPTIONS "-Wall")
    set_source_files_properties(src/speech.S PROPERTIES
            COMPILE_DEFINITIONS "SPEECH_FILE=\"${codec2_SOURCE_DIR}/raw/hts1.raw\"")

    if(A_OPUS)
        target_compile_definitions(${name} PRIVATE BENCH_OPUS=1)
        target_link_libraries(${name} PRIVATE opus)
    endif()
    if(A_C2)
        add_dependencies(${name} codebooks)
        target_sources(${name} PRIVATE ${C2_SRCS})
        set_source_files_properties(${C2_SRCS} PROPERTIES
                COMPILE_OPTIONS "-fsingle-precision-constant;-w"
                COMPILE_DEFINITIONS "NDEBUG;malloc=codec2_malloc;free=codec2_free")
        target_include_directories(${name} PRIVATE ${C2} ${GEN})
        target_compile_definitions(${name} PRIVATE
                __EMBEDDED__ FDV_ARM_MATH CODEC2_MODE_EN_DEFAULT=0)
        foreach(m ${A_C2})
            target_compile_definitions(${name} PRIVATE
                    CODEC2_MODE_${m}_EN=1 BENCH_C2_${m}=1)
        endforeach()
        target_link_libraries(${name} PRIVATE cmsisdsp)
    endif()

    set(ld ${MASTER}/STM32G491CETX_FLASH.ld)
    set_target_properties(${name} PROPERTIES LINK_DEPENDS ${ld})
    target_link_options(${name} PRIVATE -T${ld} --specs=nano.specs -Wl,--gc-sections
                        -Wl,-Map=${CMAKE_BINARY_DIR}/${name}.map)
    target_link_libraries(${name} PRIVATE m)
    add_custom_command(TARGET ${name} POST_BUILD
            COMMAND ${CMAKE_OBJCOPY} -O binary $<TARGET_FILE:${name}> ${name}.bin
            COMMAND ${CMAKE_OBJCOPY} -O ihex $<TARGET_FILE:${name}> ${name}.hex)
endfunction()

bench_image(codec-bench      OPUS C2 3200 2400 1300 700C)
bench_image(codec-bench-qemu OPUS C2 3200 2400 1300 700C DEFS BENCH_QEMU=1)
bench_image(size_none)
bench_image(size_opus        OPUS)
bench_image(size_c2_3200     C2 3200)
bench_image(size_c2_2400     C2 2400)
bench_image(size_c2_1300     C2 1300)
bench_image(size_c2_700C     C2 700C)
