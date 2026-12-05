#ifndef VITALX_TEST_ADAFRUIT_GFX_STUB_H
#define VITALX_TEST_ADAFRUIT_GFX_STUB_H

#include <stdint.h>
#include <string.h>
#include <stdlib.h>

struct GFXfont {
    uint8_t* bitmap;
    void*    glyph;
    uint16_t first;
    uint16_t last;
    uint8_t  yAdvance;
};

class Adafruit_GFX {
public:
    Adafruit_GFX(int16_t w, int16_t h) : _width(w), _height(h) {}
    virtual ~Adafruit_GFX() {}

    virtual void drawPixel(int16_t, int16_t, uint16_t) {}
    void fillScreen(uint16_t) {}
    void fillRect(int16_t, int16_t, int16_t, int16_t, uint16_t) {}
    void drawRect(int16_t, int16_t, int16_t, int16_t, uint16_t) {}
    void fillRoundRect(int16_t, int16_t, int16_t, int16_t, int16_t, uint16_t) {}
    void drawRoundRect(int16_t, int16_t, int16_t, int16_t, int16_t, uint16_t) {}
    void fillCircle(int16_t, int16_t, int16_t, uint16_t) {}
    void drawLine(int16_t, int16_t, int16_t, int16_t, uint16_t) {}
    void setFont(const GFXfont* = nullptr) {}
    void setTextWrap(bool) {}
    void setTextSize(uint8_t) {}
    void setTextColor(uint16_t) {}
    void setTextColor(uint16_t, uint16_t) {}
    void setCursor(int16_t, int16_t) {}
    void print(const char*) {}
    void getTextBounds(const char* str, int16_t x, int16_t y, int16_t* x1, int16_t* y1, uint16_t* w, uint16_t* h) {
        *x1 = x;
        *y1 = y;
        *w = (uint16_t)(strlen(str) * 8);
        *h = 14;
    }

protected:
    int16_t _width;
    int16_t _height;
};

class GFXcanvas16 : public Adafruit_GFX {
public:
    GFXcanvas16(uint16_t w, uint16_t h) : Adafruit_GFX((int16_t)w, (int16_t)h) {
        buffer = (uint16_t*)calloc((size_t)w * (size_t)h, sizeof(uint16_t));
    }
    ~GFXcanvas16() override {
        free(buffer);
    }
    uint16_t* getBuffer() const { return buffer; }
    void drawPixel(int16_t x, int16_t y, uint16_t color) override {
        if (buffer && x >= 0 && x < _width && y >= 0 && y < _height) {
            buffer[y * _width + x] = color;
        }
    }
private:
    uint16_t* buffer;
};

#endif
