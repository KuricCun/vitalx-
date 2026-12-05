#ifndef VITALX_TEST_ADAFRUIT_ST7789_STUB_H
#define VITALX_TEST_ADAFRUIT_ST7789_STUB_H

#include "Adafruit_GFX.h"

#define ST77XX_BLACK 0x0000

class Adafruit_ST7789 : public Adafruit_GFX {
public:
    Adafruit_ST7789(void*, int8_t, int8_t, int8_t) : Adafruit_GFX(240, 240) {}
    void init(uint16_t, uint16_t) {}
    void setSPISpeed(uint32_t) {}
    void setRotation(uint8_t) {}
    void drawRGBBitmap(int16_t, int16_t, uint16_t*, int16_t, int16_t) {}
};

#endif
