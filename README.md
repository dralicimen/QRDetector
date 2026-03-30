# QRDetection - Kullanim Rehberi

Bu README sadece uygulamanin kullanimini anlatir.
Sunucu baslatma/deploy/TLS kurulum adimlari bu dokumanda yer almaz.

## Model Notu
- Ana okuyucu `zxing-cpp`'dir.
- Ardindan `OpenCV QRCodeDetector` ve `opencv/qrcode_wechatqrcode` fallback olarak kullanilir.
- Opsiyonel olarak dis bir `QReader` HTTP servisi fallback'e baglanabilir.
- QReader fallback operasyon adimlari icin: `QREADER_FALLBACK.md`
- En dusuk gecikme + hasarli QR dengesi icin QReader fallback servisinin acik olmasi onerilir.
- Backend tarafinda ek bir "QR var/yok" presence-gate bulunur; QR adayi olmayan frame'lerde decode zinciri cogu zaman atlanir.
- Presence-gate false-positive/false-negative dengesini korumak icin belirli araliklarla tam scan yine zorlanir.
- Gerekli paketler `requirements.txt` dosyasindadir.

## Ne Yapar?
- Tarayicidan kamera goruntusu alir.
- Frame'i backend'e gonderir ve cok katmanli decoder zinciri ile QR tespit eder.
- Tespit edilen icerigi JSON olarak bir HTTP endpoint'ine gonderir.

## Kullanim
1. Uygulamanin size verilen URL'ini tarayicida acin.
2. `Start Camera` butonuna basin.
3. Tarayici kamera izni isterse izin verin.
4. QR kodu kameraya gosterin.
5. `Status` alaninda gonderim sonucunu kontrol edin.
6. Ihtiyac oldugunda `Stop Camera` ile kamerayi kapatin.

## Endpoint Degistirme
- Ekrandaki `Model scan endpoint` alani backend model tarama endpoint'idir.
- Varsayilan deger: `/api/scan`
- Ekrandaki `JSON POST endpoint` alanindan gonderim adresini degistirebilirsiniz.
- Varsayilan deger: `/api/qr`
- Uzak bir adrese gondermek icin tam URL girin (ornek: `https://api.example.com/qr`)

## Gonderilen JSON Formati
QR okutuldugunda istemci su payload'i gonderir:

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

Alanlar:
- `qrValue`: QR iceriginin ham metni
- `scannedAt`: Istemcide okutulma zamani (ISO)
- `isQrContentJson`: QR icerigi parse edilebilen JSON ise `true`
- `qrContentJson`: Parse edilen JSON obje (degilse `null`)

## Ornek Cikti

### Ekrandaki `Status` alani
```text
QR sent.
Value: {"orderId":123,"device":"scanner-1"}
Server response: {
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

### Model scan response (`/api/scan`)
```json
{
  "ok": true,
  "decodedValues": [
    "{\"orderId\":123,\"device\":\"scanner-1\"}"
  ],
  "count": 1,
  "decoder": "zxing-cpp",
  "inferenceMs": 47.32,
  "scannedAt": "2026-03-26T12:00:00.500000+00:00"
}
```

### Sunucu response JSON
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

## Davranis Notu
- Istemci yaklasik her 320 ms bir frame'i model endpoint'ine yollar.
- Uzun sure QR bulunamazsa istemci otomatik olarak daha yuksek cozunurluge gecerek tekrar dener.
- Ayni QR degeri kisa aralikta tekrar tekrar okunursa, istemci 2 saniyelik cooldown uygular ve tekrar gonderimi azaltir.

## Sorun Giderme
- Kamera acilmiyorsa:
  - Tarayici izinlerini kontrol edin.
  - Sayfayi HTTPS uzerinden actiginizdan emin olun.
- Gonderim hatasi (`HTTP 4xx/5xx`) goruyorsaniz:
  - `Model scan endpoint` degerini kontrol edin.
  - `JSON POST endpoint` degerini kontrol edin.
  - Sunucunun endpoint'i kabul ettigini dogrulayin.
- Model tarama hatasi goruyorsaniz:
  - Sunucuda `requirements.txt` paketlerinin kurulu oldugunu dogrulayin.
  - OpenCV kurulumunun `opencv-contrib-python` oldugunu kontrol edin.
