#ifndef VITALX_TEST_ARDUINO_STUB_H
#define VITALX_TEST_ARDUINO_STUB_H

/*
 * Minimal Arduino.h + binary.h stub for host C++11 opaque-box verification.
 * Intentionally defines binary.h macros (B0, B1, B2) and min/max macros
 * to catch real Arduino IDE macro collision bugs in VitalX headers.
 */

#include <stdint.h>
#include <stddef.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

#define B0 0
#define B1 1
#define B2 2

#ifndef min
#define min(a,b) ((a)<(b)?(a):(b))
#endif
#ifndef max
#define max(a,b) ((a)>(b)?(a):(b))
#endif

#define HIGH 0x1
#define LOW  0x0
#define INPUT_PULLUP 0x05

static inline uint32_t millis() { return 0u; }
static inline void delay(uint32_t) {}

#endif
