set -e
apk add --no-cache openssl >/dev/null
C=/certs
if [ ! -f $C/ca.crt ] || [ ! -f $C/ca.key ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -keyout $C/ca.key -out $C/ca.crt -subj "/CN=SmartHouse Equipe CA" -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" 2>/dev/null
  rm -f $C/ip2
  echo "autorite de certification creee"
fi
{ echo 'const char CA_CERT[] = R"EOF('; cat $C/ca.crt; echo ')EOF";'; } > $C/arduino_ca.h
if [ ! -f $C/broker.crt ] || [ ! -f $C/dashboard.crt ] || [ "$(cat $C/ip2 2>/dev/null)" != "$HOST_IP" ]; then
  for n in broker dashboard; do
    openssl req -newkey rsa:2048 -nodes -keyout $C/$n.key -out $C/$n.csr -subj "/CN=$HOST_IP" 2>/dev/null
    printf "subjectAltName=IP:%s,DNS:%s,DNS:localhost,IP:127.0.0.1,DNS:mosquitto\nextendedKeyUsage=serverAuth\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\n" "$HOST_IP" "$HOST_IP" > $C/$n.ext
    openssl x509 -req -in $C/$n.csr -CA $C/ca.crt -CAkey $C/ca.key -CAcreateserial -out $C/$n.crt -days 397 -sha256 -extfile $C/$n.ext 2>/dev/null
  done
  echo "$HOST_IP" > $C/ip2
  echo "certificats broker + dashboard crees pour $HOST_IP"
fi
chmod 644 $C/broker.key $C/dashboard.key $C/broker.crt $C/dashboard.crt $C/ca.crt
P=/auth/passwd
rm -f $P
touch $P
chmod 0700 $P
mosquitto_passwd -b $P smarthouse-carte "$MQTT_CARTE_PASS"
mosquitto_passwd -b $P smarthouse-serveur "$MQTT_SERVEUR_PASS"
chown 1883:1883 $P
echo "init ok ($HOST_IP)"
