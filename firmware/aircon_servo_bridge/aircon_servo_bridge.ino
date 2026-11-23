// Smart aircon servo bridge: laptop (aircon-web --backend arduino) -> USB serial -> servo PWM.
//
// Protocol (ASCII lines, 115200 baud), mirrored by src/aircon_control/arduino_bridge.py:
//   V                -> OK V AIRCON-SERVO 1 <MIN_US> <MAX_US>
//   S <pin> <pulse>  -> OK S <pin> <pulse>   | ERR <reason>
//   H                -> OK H                 (heartbeat)
//   X                -> OK X                 (detach all servos)
//
// Safety:
// - No pulse is sent at boot. A pin is attached only on its first valid S command,
//   so power-up does not jerk the louver to a default angle.
// - Pulses outside [MIN_US, MAX_US] and pins outside 2..13 are rejected, not clamped.
// - Watchdog: if no valid line arrives for WATCHDOG_MS, every servo is detached
//   (pulses stop) and "WD" is printed once. Keep the host heartbeat faster than this.
// - Power servos from a separate 5-6 V supply; tie its GND to the Arduino GND.

#include <Servo.h>

const unsigned long BAUD = 115200;
const int MIN_US = 1000;
const int MAX_US = 2000;
const unsigned long WATCHDOG_MS = 1500;
const int FIRST_PIN = 2;
const int LAST_PIN = 13;

Servo servos[LAST_PIN + 1];
bool attached[LAST_PIN + 1];
char line[32];
byte length = 0;
unsigned long lastValid = 0;
bool watchdogTripped = false;

void detachAll() {
  for (int pin = FIRST_PIN; pin <= LAST_PIN; pin++) {
    if (attached[pin]) {
      servos[pin].detach();
      attached[pin] = false;
    }
  }
}

void handle(char *text) {
  char command = text[0];
  if (command == 'V' && text[1] == '\0') {
    Serial.print(F("OK V AIRCON-SERVO 1 "));
    Serial.print(MIN_US);
    Serial.print(' ');
    Serial.println(MAX_US);
  } else if (command == 'H' && text[1] == '\0') {
    Serial.println(F("OK H"));
  } else if (command == 'X' && text[1] == '\0') {
    detachAll();
    Serial.println(F("OK X"));
  } else if (command == 'S') {
    int pin = 0, pulse = 0;
    if (sscanf(text, "S %d %d", &pin, &pulse) != 2) {
      Serial.println(F("ERR syntax"));
      return;
    }
    if (pin < FIRST_PIN || pin > LAST_PIN) {
      Serial.println(F("ERR pin"));
      return;
    }
    if (pulse < MIN_US || pulse > MAX_US) {
      Serial.println(F("ERR range"));
      return;
    }
    if (!attached[pin]) {
      servos[pin].attach(pin, MIN_US, MAX_US);
      attached[pin] = true;
    }
    servos[pin].writeMicroseconds(pulse);
    Serial.print(F("OK S "));
    Serial.print(pin);
    Serial.print(' ');
    Serial.println(pulse);
  } else {
    Serial.println(F("ERR command"));
    return;
  }
  lastValid = millis();
  watchdogTripped = false;
}

void setup() {
  Serial.begin(BAUD);
  for (int pin = 0; pin <= LAST_PIN; pin++) attached[pin] = false;
  lastValid = millis();
  Serial.println(F("BOOT AIRCON-SERVO"));
}

void loop() {
  while (Serial.available() > 0) {
    char c = Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      line[length] = '\0';
      if (length > 0) handle(line);
      length = 0;
    } else if (length < sizeof(line) - 1) {
      line[length++] = c;
    } else {
      length = 0;  // overlong line: drop it
      Serial.println(F("ERR length"));
    }
  }
  if (!watchdogTripped && millis() - lastValid > WATCHDOG_MS) {
    detachAll();
    watchdogTripped = true;
    Serial.println(F("WD"));
  }
}
