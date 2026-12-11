#include <WiFiS3.h>
#include <ArduinoMqttClient.h>
#include <Wire.h>
#include <SPI.h>
#include <Adafruit_Sensor.h>
#include <Adafruit_BME680.h>
#include "src/ArduCAM/ArduCAM.h"
#include "src/ArduCAM/memorysaver.h"
#include "arduino_secrets.h"
#include "arduino_ca.h"

const int PIN_CAMERA_CS = 10;
const int PIN_ULTRASON_TRIG = 7;
const int PIN_ULTRASON_ECHO = 8;
const int PIN_RGB_ROUGE = 3;
const int PIN_RGB_VERT = 5;
const int PIN_BUZZER = 2;
const uint8_t ADDR_I2C_BME680 = 0x77;
const bool BUZZER_INSTALLE = true;

const int MQTT_PORT = 8883;
const char CLIENT_ID[] = "smarthouse-carte";
const unsigned long KEEPALIVE_MS = 15000;

const char TOPIC_CONNEXION[] = "smarthouse/carte/connexion";
const char TOPIC_ETAT[] = "smarthouse/carte/etat";
const char TOPIC_MESURES[] = "smarthouse/carte/mesures";
const char TOPIC_DUREES[] = "smarthouse/carte/durees";
const char TOPIC_EVENEMENT[] = "smarthouse/carte/evenement";
const char TOPIC_ACK[] = "smarthouse/carte/ack";
const char TOPIC_ANNONCE[] = "smarthouse/carte/image/annonce";
const char TOPIC_COMMANDE[] = "smarthouse/serveur/commande";

const unsigned long PERIODE_MESURES_MS = 15000;
const unsigned long PERIODE_DUREES_MS = 60000;
const unsigned long PERIODE_IMAGE_MS = 3000;
const unsigned long DEMI_PERIODE_VOYANT_MS = 500;
const unsigned long PERIODE_RECONNEXION_MS = 5000;
const unsigned long DELAI_ULTRASON_MS = 60;
const unsigned long PAUSE_CYCLE_ULTRASON_MS = 200;
const unsigned long TIMEOUT_ECHO_US = 30000;
const unsigned long TIMEOUT_CAPTURE_MS = 3000;

const uint8_t MESURES_PAR_CYCLE = 5;
const uint8_t MESURES_MIN_RETENUES = 3;
const float BUTEE_BASSE_CM = 4.0;
const float BUTEE_HAUTE_CM = 385.0;
const float ECART_MAX_CM = 2.0;
const float SEUIL_DETECTION_CM = 11.0;
const float VITESSE_SON_CM_US = 0.0343;

const size_t TAILLE_MORCEAU = 1024;
const uint32_t TAILLE_MAX_TAMPON = 60000;

enum Alarme { LATENT, INTRUSION, ALERTE };

WiFiSSLClient reseau;
MqttClient mqtt(reseau);
Adafruit_BME680 bme;
ArduCAM camera(OV5642, PIN_CAMERA_CS);

bool bmePresent = false;
bool cameraPresente = false;

Alarme alarme = LATENT;
bool buzzer = false;
bool diffusion = false;
bool rougeAllume = false;
unsigned long dernierBasculement = 0;

unsigned long seqMesures = 0;
unsigned long seqEvenements = 0;
unsigned long numImage = 0;

unsigned long dureeBuzzer = 0;
unsigned long dureeVert = 0;
unsigned long dureeRouge = 0;
unsigned long dureeCamera = 0;
unsigned long dernierCompte = 0;

unsigned long dernierEnvoiMesures = 0;
unsigned long dernierEnvoiDurees = 0;
unsigned long prochaineImage = 0;
unsigned long derniereTentative = 0;
bool premiereTentative = true;

float lectures[MESURES_PAR_CYCLE];
uint8_t nbPings = 0;
uint8_t nbRetenues = 0;
unsigned long prochainPing = 0;

unsigned long dernierId = 0;
const char *dernierResultat = "ok";

uint8_t morceau[TAILLE_MORCEAU];

void comptabiliser() {
  unsigned long maintenant = millis();
  unsigned long dt = maintenant - dernierCompte;
  dernierCompte = maintenant;
  if (alarme == LATENT) dureeVert += dt;
  else dureeRouge += dt;
  if (buzzer && BUZZER_INSTALLE) dureeBuzzer += dt;
}

void appliquerBuzzer() {
  digitalWrite(PIN_BUZZER, (buzzer && BUZZER_INSTALLE) ? HIGH : LOW);
}

void voyantVert() {
  rougeAllume = false;
  digitalWrite(PIN_RGB_ROUGE, LOW);
  digitalWrite(PIN_RGB_VERT, HIGH);
}

void voyantRougeDepart() {
  rougeAllume = true;
  dernierBasculement = millis();
  digitalWrite(PIN_RGB_VERT, LOW);
  digitalWrite(PIN_RGB_ROUGE, HIGH);
}

void majVoyant() {
  if (alarme == LATENT) return;
  if (millis() - dernierBasculement >= DEMI_PERIODE_VOYANT_MS) {
    rougeAllume = !rougeAllume;
    dernierBasculement = millis();
    digitalWrite(PIN_RGB_ROUGE, rougeAllume ? HIGH : LOW);
  }
}

const char *texteAlarme() {
  if (alarme == INTRUSION) return "intrusion";
  if (alarme == ALERTE) return "alerte";
  return "latent";
}

void publierJson(const char *topic, const String &json, bool retenu, uint8_t qos) {
  if (!mqtt.connected()) return;
  mqtt.beginMessage(topic, retenu, qos);
  mqtt.print(json);
  mqtt.endMessage();
}

void publierEtat() {
  String json = String("{\"alarme\":\"") + texteAlarme() +
                "\",\"buzzer\":" + (buzzer ? "true" : "false") +
                ",\"voyant\":\"" + (alarme == LATENT ? "vert" : "rouge") +
                "\",\"diffusion\":" + (diffusion ? "true" : "false") + "}";
  publierJson(TOPIC_ETAT, json, true, 1);
}

void publierMesures() {
  if (!bmePresent || !bme.performReading()) {
    Serial.println("BME680 : lecture impossible");
    return;
  }
  long pressionPa = (long)(bme.pressure + 0.5);
  unsigned long gazOhm = (unsigned long)bme.gas_resistance;
  if (isnan(bme.temperature) || isnan(bme.humidity) || gazOhm == 0) return;
  String json = String("{\"seq\":") + seqMesures +
                ",\"temperature\":" + String(bme.temperature, 2) +
                ",\"humidite\":" + String(bme.humidity, 2) +
                ",\"pression_pa\":" + pressionPa +
                ",\"gaz_ohm\":" + gazOhm + "}";
  publierJson(TOPIC_MESURES, json, false, 0);
  Serial.println(json);
  seqMesures++;
}

void publierDurees() {
  comptabiliser();
  String json = String("{\"depuis\":") + millis() +
                ",\"buzzer\":" + (BUZZER_INSTALLE ? dureeBuzzer : 0UL) +
                ",\"voyant_vert\":" + dureeVert +
                ",\"voyant_rouge\":" + dureeRouge +
                ",\"camera\":" + dureeCamera + "}";
  publierJson(TOPIC_DUREES, json, false, 0);
}

void publierAck(unsigned long id, const String &cmd, const char *resultat) {
  String json = String("{\"id\":") + id + ",\"cmd\":\"" + cmd +
                "\",\"resultat\":\"" + resultat + "\"}";
  publierJson(TOPIC_ACK, json, false, 1);
  Serial.println(json);
}

void changerDiffusion(bool active) {
  if (diffusion == active) return;
  diffusion = active;
  if (active) prochaineImage = millis();
}

const char *executer(const String &mot) {
  if (mot == "OBTENIR") {
    if (alarme == ALERTE && buzzer) return "refuse";
    changerDiffusion(true);
    return "ok";
  }
  if (mot == "ARRETER_DIFFUSION") {
    changerDiffusion(false);
    return "ok";
  }
  if (mot == "ALERTER") {
    if (alarme == ALERTE) return "ok";
    changerDiffusion(false);
    comptabiliser();
    if (alarme == LATENT) voyantRougeDepart();
    alarme = ALERTE;
    buzzer = true;
    appliquerBuzzer();
    return "ok";
  }
  if (mot == "STOP_BUZZER") {
    if (alarme == ALERTE && buzzer) {
      comptabiliser();
      buzzer = false;
      appliquerBuzzer();
    }
    return "ok";
  }
  if (mot == "REARMER") {
    if (alarme == LATENT) return "ok";
    comptabiliser();
    alarme = LATENT;
    buzzer = false;
    appliquerBuzzer();
    voyantVert();
    nbPings = 0;
    nbRetenues = 0;
    prochainPing = millis() + PAUSE_CYCLE_ULTRASON_MS;
    return "ok";
  }
  return "inconnu";
}

bool motValide(const String &mot) {
  if (mot.length() == 0 || mot.length() > 20) return false;
  for (unsigned int i = 0; i < mot.length(); i++) {
    char c = mot[i];
    if (!((c >= 'A' && c <= 'Z') || c == '_')) return false;
  }
  return true;
}

bool lireId(const String &texte, unsigned long &id) {
  if (texte.length() == 0 || texte.length() > 10) return false;
  for (unsigned int i = 0; i < texte.length(); i++) {
    if (texte[i] < '0' || texte[i] > '9') return false;
  }
  if (texte.length() == 10 && texte > String("4294967295")) return false;
  id = strtoul(texte.c_str(), NULL, 10);
  return id >= 1;
}

void surCommande(int taille) {
  String recu;
  while (mqtt.available()) {
    char c = (char)mqtt.read();
    if (recu.length() < 64) recu += c;
  }
  recu.trim();
  int espace = recu.indexOf(' ');
  String mot = espace < 0 ? recu : recu.substring(0, espace);
  String texteId = espace < 0 ? String("") : recu.substring(espace + 1);
  texteId.trim();
  String motAck = motValide(mot) ? mot : String("");
  unsigned long id = 0;
  if (!lireId(texteId, id)) {
    publierAck(0, motAck, "inconnu");
    return;
  }
  if (id < dernierId) {
    publierAck(id, motAck, "ok");
    return;
  }
  if (id == dernierId) {
    publierAck(id, motAck, dernierResultat);
    return;
  }
  Alarme avant = alarme;
  bool buzzerAvant = buzzer;
  bool diffusionAvant = diffusion;
  const char *resultat = motValide(mot) ? executer(mot) : "inconnu";
  dernierId = id;
  dernierResultat = resultat;
  publierAck(id, motAck, resultat);
  if (alarme != avant || buzzer != buzzerAvant || diffusion != diffusionAvant) publierEtat();
}

float mesurerCm() {
  digitalWrite(PIN_ULTRASON_TRIG, LOW);
  delayMicroseconds(2);
  digitalWrite(PIN_ULTRASON_TRIG, HIGH);
  delayMicroseconds(10);
  digitalWrite(PIN_ULTRASON_TRIG, LOW);
  unsigned long d = pulseIn(PIN_ULTRASON_ECHO, HIGH, TIMEOUT_ECHO_US);
  if (d == 0) return -1;
  return d * VITESSE_SON_CM_US / 2.0;
}

void trier(float t[], uint8_t n) {
  for (uint8_t i = 1; i < n; i++) {
    float v = t[i];
    int j = i - 1;
    while (j >= 0 && t[j] > v) {
      t[j + 1] = t[j];
      j--;
    }
    t[j + 1] = v;
  }
}

void detecterIntrusion(float mediane) {
  comptabiliser();
  alarme = INTRUSION;
  voyantRougeDepart();
  seqEvenements++;
  String json = String("{\"seq\":") + seqEvenements +
                ",\"type\":\"intrusion\",\"distance_cm\":" + String(mediane, 1) + "}";
  publierJson(TOPIC_EVENEMENT, json, false, 1);
  publierEtat();
  Serial.println(json);
}

void surveiller() {
  if (alarme != LATENT || !mqtt.connected()) return;
  if ((long)(millis() - prochainPing) < 0) return;
  float cm = mesurerCm();
  if (cm > BUTEE_BASSE_CM && cm < BUTEE_HAUTE_CM) lectures[nbRetenues++] = cm;
  nbPings++;
  if (nbPings < MESURES_PAR_CYCLE) {
    prochainPing = millis() + DELAI_ULTRASON_MS;
    return;
  }
  uint8_t n = nbRetenues;
  nbPings = 0;
  nbRetenues = 0;
  prochainPing = millis() + PAUSE_CYCLE_ULTRASON_MS;
  if (n < MESURES_MIN_RETENUES) return;
  trier(lectures, n);
  if (lectures[n - 1] - lectures[0] > ECART_MAX_CM) return;
  float mediane = lectures[n / 2];
  if (mediane < SEUIL_DETECTION_CM) detecterIntrusion(mediane);
}

bool initCamera() {
  pinMode(PIN_CAMERA_CS, OUTPUT);
  digitalWrite(PIN_CAMERA_CS, HIGH);
  camera.write_reg(ARDUCHIP_TEST1, 0x55);
  delay(10);
  if (camera.read_reg(ARDUCHIP_TEST1) != 0x55) return false;
  camera.set_format(JPEG);
  camera.InitCAM();
  camera.write_reg(ARDUCHIP_TIM, VSYNC_LEVEL_MASK);
  camera.OV5642_set_JPEG_size(OV5642_320x240);
  delay(1000);
  camera.clear_fifo_flag();
  return true;
}

void envoyerMorceau(unsigned long img, unsigned int index, size_t n) {
  char topic[48];
  snprintf(topic, sizeof(topic), "smarthouse/carte/image/%lu/%u", img, index);
  mqtt.beginMessage(topic, (unsigned long)n, false, 0);
  mqtt.write(morceau, n);
  mqtt.endMessage();
}

void envoyerImage() {
  if (!cameraPresente || !mqtt.connected()) return;
  unsigned long debut = millis();
  camera.flush_fifo();
  camera.clear_fifo_flag();
  camera.start_capture();
  while (!camera.get_bit(ARDUCHIP_TRIG, CAP_DONE_MASK)) {
    majVoyant();
    if (millis() - debut > TIMEOUT_CAPTURE_MS) {
      dureeCamera += millis() - debut;
      Serial.println("camera : capture non terminee");
      return;
    }
  }
  dureeCamera += millis() - debut;
  uint32_t longueur = camera.read_fifo_length();
  if (longueur == 0 || longueur >= TAILLE_MAX_TAMPON) {
    camera.clear_fifo_flag();
    Serial.println("camera : taille du tampon refusee");
    return;
  }
  camera.CS_LOW();
  camera.set_fifo_burst();
  uint32_t lus = 0;
  uint8_t precedent = 0;
  bool debutTrouve = false;
  while (lus < longueur) {
    uint8_t octet = SPI.transfer(0x00);
    lus++;
    if (precedent == 0xFF && octet == 0xD8) {
      debutTrouve = true;
      break;
    }
    precedent = octet;
  }
  if (!debutTrouve) {
    camera.CS_HIGH();
    camera.clear_fifo_flag();
    Serial.println("camera : pas de FF D8");
    return;
  }
  uint32_t taille = longueur - lus + 2;
  unsigned int morceaux = (taille + TAILLE_MORCEAU - 1) / TAILLE_MORCEAU;
  numImage++;
  String annonce = String("{\"img\":") + numImage + ",\"taille\":" + taille +
                   ",\"morceaux\":" + morceaux + "}";
  publierJson(TOPIC_ANNONCE, annonce, false, 0);
  uint32_t reste = taille;
  for (unsigned int i = 0; i < morceaux; i++) {
    size_t n = reste < TAILLE_MORCEAU ? reste : TAILLE_MORCEAU;
    size_t k = 0;
    if (i == 0) {
      morceau[0] = 0xFF;
      morceau[1] = 0xD8;
      k = 2;
    }
    for (; k < n; k++) morceau[k] = SPI.transfer(0x00);
    envoyerMorceau(numImage, i, n);
    reste -= n;
    majVoyant();
  }
  camera.CS_HIGH();
  camera.clear_fifo_flag();
}

void connecterWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;
  Serial.print("WiFi...");
  WiFi.begin(SECRET_SSID, SECRET_PASS);
  unsigned long debut = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - debut < 10000) {
    majVoyant();
    delay(100);
  }
  if (WiFi.status() == WL_CONNECTED) {
    Serial.print(" OK ");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println(" echec");
  }
}

void connecterMqtt() {
  mqtt.setId(CLIENT_ID);
  mqtt.setUsernamePassword(SECRET_MQTT_USER, SECRET_MQTT_PASS);
  mqtt.setKeepAliveInterval(KEEPALIVE_MS);
  mqtt.setCleanSession(true);
  mqtt.beginWill(TOPIC_CONNEXION, true, 1);
  mqtt.print("{\"en_ligne\":false}");
  mqtt.endWill();
  if (!mqtt.connect(SECRET_BROKER, MQTT_PORT)) {
    Serial.print("MQTT erreur ");
    Serial.println(mqtt.connectError());
    return;
  }
  Serial.println("MQTT OK (TLS)");
  mqtt.subscribe(TOPIC_COMMANDE, 1);
  publierJson(TOPIC_CONNEXION, String("{\"en_ligne\":true}"), true, 1);
  publierEtat();
}

void maintenirConnexion() {
  if (WiFi.status() == WL_CONNECTED && mqtt.connected()) return;
  if (!premiereTentative && millis() - derniereTentative < PERIODE_RECONNEXION_MS) return;
  premiereTentative = false;
  derniereTentative = millis();
  connecterWiFi();
  if (WiFi.status() == WL_CONNECTED && !mqtt.connected()) connecterMqtt();
}

void setup() {
  Serial.begin(115200);
  delay(1500);
  pinMode(PIN_ULTRASON_TRIG, OUTPUT);
  pinMode(PIN_ULTRASON_ECHO, INPUT);
  digitalWrite(PIN_ULTRASON_TRIG, LOW);
  pinMode(PIN_BUZZER, OUTPUT);
  digitalWrite(PIN_BUZZER, LOW);
  pinMode(PIN_RGB_ROUGE, OUTPUT);
  pinMode(PIN_RGB_VERT, OUTPUT);
  voyantVert();
  Wire.begin();
  SPI.begin();
  bmePresent = bme.begin(ADDR_I2C_BME680);
  if (bmePresent) {
    bme.setTemperatureOversampling(BME680_OS_8X);
    bme.setHumidityOversampling(BME680_OS_2X);
    bme.setPressureOversampling(BME680_OS_4X);
    bme.setIIRFilterSize(BME680_FILTER_SIZE_3);
    bme.setGasHeater(320, 150);
  }
  Serial.println(bmePresent ? "BME680 OK" : "BME680 absent (0x77)");
  cameraPresente = initCamera();
  Serial.println(cameraPresente ? "Camera OK" : "Camera : le bus SPI ne repond pas");
  reseau.setCACert(CA_CERT);
  mqtt.onMessage(surCommande);
  dernierCompte = millis();
  prochainPing = millis();
  maintenirConnexion();
  dernierEnvoiMesures = millis() - PERIODE_MESURES_MS;
  dernierEnvoiDurees = millis();
}

void loop() {
  maintenirConnexion();
  mqtt.poll();
  comptabiliser();
  majVoyant();
  surveiller();
  if (millis() - dernierEnvoiMesures >= PERIODE_MESURES_MS) {
    dernierEnvoiMesures = millis();
    publierMesures();
  }
  if (millis() - dernierEnvoiDurees >= PERIODE_DUREES_MS) {
    dernierEnvoiDurees = millis();
    publierDurees();
  }
  if (diffusion && (long)(millis() - prochaineImage) >= 0) {
    prochaineImage = millis() + PERIODE_IMAGE_MS;
    envoyerImage();
  }
}
