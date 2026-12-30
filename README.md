# StockWatch

Amazon.fr 盘点工作台，适用于 Windows。支持手动核对、运营池历史对照和 CD 正式队列。当前版本为 2.8，默认核对法国邮编 93120。

## 快速启动

1. 在 Windows 10 或 11 上安装 64 位 Python 3.14、Python Launcher 和 Google Chrome 正式版。
2. 将项目解压到可写的独立目录，首次运行 `setup.cmd` 安装依赖。也可在项目目录依次执行 `py -3.14 -m venv .venv` 和 `.venv\Scripts\python.exe -m pip install -r requirements.txt`。
3. 双击 `start.cmd`，或运行 `py -3.14 -s -B -X utf8 desk.py`。程序使用基础解释器并读取项目内的依赖。普通启动不会领取任务。
4. 在「盘点环境」中检查地区。手动测试可直接导入 ASIN，不需要 CD 配置。扩展安装与登录由使用者在独立 Chrome 中完成。

## 接入 CD

正式盘点和历史对照需要现有的 CD 服务。服务器、业务数据库、配对凭据和浏览器资料均未随项目分发。

- 在项目根目录创建 `server.txt`，只填服务器 IPv4 地址，例如 `192.0.2.1`。程序通过 HTTPS 连接 8794 端口。
- 向管理员获取与服务器地址匹配的可信证书，保存为根目录的 `i7.crt`。不要复制服务器私钥。
- 在「正式盘点」选择店铺并点击「检查配对」。首次使用时在服务器上核对设备和配对码。每台电脑单独配对。
- 确认启动正式盘点后，回传可能触发价格、库存和上下架操作。先用手动测试或运营池对照核对结果。

档位、退避、重采和异常处理见[使用说明](使用说明.md)。

## 本地验证

在项目目录运行下列命令。测试使用模拟队列和本地页面，部分用例会启动 Chrome。

```powershell
py -3.14 -s -B -X utf8 -c "import desk, unittest; unittest.main(module=None, argv=['unittest','discover'])"
```

更新时保留本机 `data`、`reports`、`server.txt` 和 `i7.crt`。请勿将这些文件夹或文件提交到仓库。仓库使用文件白名单，新建源文件时需同步更新 `.gitignore`。
