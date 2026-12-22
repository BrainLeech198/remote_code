# Windows x64 便携构建

从项目根目录创建独立构建环境，使用 Python 3.13 x64。

~~~powershell
python -m venv build/LAN-01/R01/venv
.\build\LAN-01\R01\venv\Scripts\python.exe -m pip install -r requirements-lan-build.txt
.\build\LAN-01\R01\venv\Scripts\python.exe -m PyInstaller --noconfirm --workpath build/LAN-01/R01/pyi --distpath dist/LAN-01/R01 packaging/lan/RemoteCtl-Agent.spec
Compress-Archive -Path dist/LAN-01/R01/RemoteCtl-Agent -DestinationPath dist/LAN-01/R01/RemoteCtl-Agent.zip
~~~

输出目录应为空。保留整个目录及内部依赖。当前构建未签名。
