# QRDetection Dokumantasyon

## Amac
Bu proje, tarayicidan kamera videosu alir, QR kodu tespit eder ve okunan veriyi JSON olarak sunucuya gonderir.

## Bilesenler
- `index.html`: Kamera acma, QR okuma ve JSON `POST` islemi.
- `main.py`: Statik dosya sunumu + `POST /api/qr` endpoint'i + HTTPS sunucu.

## Akis
1. Kullanici tarayicida sayfayi acar.
2. `Start Camera` ile kamera akisi baslar.
3. QR tespit edilince payload `POST /api/qr` endpoint'ine gider.
4. Sunucu gelen JSON'u loglar ve JSON response dondurur.

## Gereksinimler
- Python 3.13+ (`py` komutu ile calisacak sekilde)
- HTTPS icin PEM formatinda sertifika ve private key:
  - `cert.pem`
  - `key.pem`

## Calistirma

### 1) HTTPS ile disariya acik calisma (onerilen)
```powershell
py main.py --host 0.0.0.0 --public-host 20.0.0.37 --port 443 --certfile .\cert.pem --keyfile .\key.pem
```

Tarayicidan:
`https://20.0.0.37/`

### 2) Lokal test (HTTPS kapali)
```powershell
py main.py --no-https --host 127.0.0.1 --public-host 127.0.0.1 --port 8000
```

Tarayicidan:
`http://127.0.0.1:8000/`

## Windows Firewall
Disaridan erisim icin ilgili portu acin:
```powershell
netsh advfirewall firewall add rule name="QRDetection 443" dir=in action=allow protocol=TCP localport=443
```

Cloud/VPS kullaniyorsaniz security group veya network ACL tarafinda da ayni port acik olmali.

## API

### Endpoint
- `POST /api/qr`

### Ornek istek payload'i
```json
{
  "qrValue": "{\"orderId\":123,\"device\":\"scanner-1\"}",
  "scannedAt": "2026-03-26T12:00:00.000Z",
  "isQrContentJson": true,
  "qrContentJson": {
    "orderId": 123,
    "device": "scanner-1"
  }
}
```

### Ornek response
```json
{
  "ok": true,
  "receivedAt": "2026-03-26T12:00:01.000000+00:00",
  "received": {
    "qrValue": "{\"orderId\":123,\"device\":\"scanner-1\"}",
    "scannedAt": "2026-03-26T12:00:00.000Z",
    "isQrContentJson": true,
    "qrContentJson": {
      "orderId": 123,
      "device": "scanner-1"
    }
  }
}
```

## Parametreler (`main.py`)
- `--host`: Sunucunun bind edecegi adres. Dis erisim icin `0.0.0.0`.
- `--public-host`: Logda gosterilen dis IP/domain.
- `--port`: Dinleme portu.
- `--https / --no-https`: HTTPS ac/kapat.
- `--certfile`: PEM sertifika yolu.
- `--keyfile`: PEM private key yolu.

## Sik Karsilasilan Hatalar
- `TLS config error: Certificate file not found`
  - `--certfile`/`--keyfile` yolu yanlis veya dosya yok.
- `Bind failed ... Use --host 0.0.0.0`
  - Yerel olmayan IP adresine bind edilmeye calisiliyor.
- Tarayicida kamera acilmiyor
  - HTTPS zorunlu olabilir veya sertifika guvenilmiyor olabilir.
  - Mobil cihazda self-signed sertifika genelde manuel guven gerektirir.

## Notlar
- `index.html` varsayilan olarak `POST /api/qr` endpoint'ine gonderir.
- Ayni QR'in surekli okunmasini azaltmak icin istemci tarafinda kisa bir tekrar engelleme (cooldown) bulunur.
