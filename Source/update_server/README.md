# 飞船工具箱更新服务

此目录是 `https://update.327802521.xyz` 的 Django 服务源码。部署目录是服务器上的 `/opt/update-server`。客户端固定使用 `product_key=feichuan-reader`、`platform=windows`、`channel=stable`，向 `/api/v1/updates/check` 传入当前版本。

服务只返回已发布的最新版本，下载链接由服务端生成。发布新版时会删除同一产品、平台、渠道的旧记录与旧安装包；服务不保存下载日志。新安装包文件名为 `飞船工具箱-Setup-版本号.exe`，旧名称 `飞船阅读-Setup-版本号.exe` 继续兼容。服务端和客户端均校验 SHA-256，客户端校验失败不会执行安装包。

部署依赖见 `requirements.txt`，systemd 和 Nginx 配置在 `deploy/`。Django 密钥保存在服务器 `/etc/update-server.env`，管理员账号凭据保存在服务器 `/root/.feichuan-update-admin`，两个文件均仅限 root 读取，不纳入仓库。更新服务独立于飞船工具箱的本地用户配置、论坛凭据和下载工具数据。
