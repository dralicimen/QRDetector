# QReader Fallback Kurulumu

Bu dokuman, agir ama daha dayanikli `QReader` fallback servisini ayri bir Python ortaminda calistirmak icindir.

## 1) Ayri ortam kur
```powershell
.\setup_qreader_service.ps1
```

## 2) QReader servisini baslat
```powershell
.\.venv-qreader\Scripts\python.exe qreader_service.py --host 127.0.0.1 --port 8010 --model-size s --min-confidence 0.45
```

## 3) Ana sunucuyu QReader fallback ile ac
```powershell
.\.venv\Scripts\python.exe main.py --qreader-fallback --qreader-service-url http://127.0.0.1:8010/scan --qreader-timeout-ms 1400 --qreader-min-interval-ms 1000
```

## Notlar
- Zincir sirasi: `zxing-cpp -> qreader-service -> OpenCV QRCodeDetector -> OpenCV WeChat`.
- QReader sadece hizli zincir basarisiz oldugunda devreye girer.
- `qreader_service.py` kendi model agirliklarini ilk acilista indirebilir.
