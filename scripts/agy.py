import tinytuya
from scapy.all import rdpcap, TCP, UDP, Raw

DEVICE_ID = "82127471f4cfa2caeaf3"
LOCAL_KEY = "8O:A_/vRzZz8i9Rp"

# Initialize TinyTuya cipher for protocol 3.3
cipher = tinytuya.AESCipher(LOCAL_KEY.encode('utf-8'))

packets = rdpcap("scale_weighin.pcap")

for pkt in packets:
    if pkt.haslayer(Raw):
        payload = pkt[Raw].load
        # Look for Tuya 0x000055AA magic header
        if b'\x00\x00\x55\xaa' in payload:
            try:
                # Strip Tuya 3.3 header/footer or parse with tinytuya
                msg = tinytuya.unpack_message(payload, hmac_key=None, header=None, no_retcode=False)
                decrypted = cipher.decrypt(msg.payload, use_base64=False)
                print(f"CMD: {hex(msg.cmd)} | Payload: {decrypted}")
            except Exception as e:
                # Cloud MQTT/HTTPS packets on port 8883/443 use TLS; local UDP uses 6666/6667
                pass
