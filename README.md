# X6 多租户薪资系统

这是把现有 `merge.py`、`insert.py`、`sum.py` 计算逻辑改造成的第一版 Web SaaS。

当前已经支持：

- 一套后端算法，多运营商租户隔离
- 长期文件版本管理
- 每日计算任务管理
- 历史归档浏览与下载
- 账号权限与管理员后台
- 次数余额与次数流水
- 月度汇总自动生成

## 首次启动管理员账号

首次启动时，系统会按 `.env` 中的管理员配置自动创建系统管理员账号。

正式上线前请务必确认这些值已经改成你自己的：

- 管理员密码
- `.env` 中的 `SECRET_KEY`
- 数据库存储位置
- 文件存储目录

## 页面入口

- `/login` 登录
- `/` 概览页
- `/configs` 长期文件管理
- `/jobs` 每日计算
- `/archives` 历史归档
- `/users` 账号管理
- `/tenant-settings` 租户设置
- `/quota-ledgers` 次数流水
- `/profile` 我的账号

## 本地启动

```bash
uvicorn saas_app.main:app --host 0.0.0.0 --port 8000
```

本地访问：

```text
http://127.0.0.1:8000/login
```

如果只想简单测试服务器公网访问，也可以直接用服务器 IP：

```text
http://your-server-ip:8000/login
```

但正式给客户使用时，更推荐 `nginx + 80/443 + 域名 + HTTPS`。

## 环境变量

把 `.env.example` 复制为 `.env` 后修改：

- `SECRET_KEY`
- `DATABASE_URL`
- `STORAGE_ROOT`
- `ADMIN_USERNAME`
- `ADMIN_PASSWORD`

## requirements

建议先安装依赖：

```bash
pip install -r requirements.txt
```

## 文件隔离结构

系统运行后会在 `saas_storage/` 下生成：

```text
saas_storage/
  tenant_{id}/
    configs/
    jobs/
      job_{id}/
        input/
        output/
    monthly/
```

## Debian 部署步骤

下面以你的 Debian 服务器为例，假设最终项目放在 `/opt/x6_saas`。

### 1. 安装系统依赖

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip nginx
```

### 2. 上传项目

把本地整个项目目录上传到服务器，例如：

```text
/opt/x6_saas
```

### 3. 创建虚拟环境并安装依赖

```bash
cd /opt/x6_saas
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### 4. 配置环境变量

```bash
cp .env.example .env
```

然后编辑 `.env`，至少修改：

```env
SECRET_KEY=换成一串你自己的长随机字符串
DATABASE_URL=sqlite:////opt/x6_saas/instance/x6_saas.db
STORAGE_ROOT=/opt/x6_saas/saas_storage
ADMIN_USERNAME=你的管理员账号
ADMIN_PASSWORD=你的管理员密码
```

### 5. 先手动启动测试

```bash
cd /opt/x6_saas
source .venv/bin/activate
uvicorn saas_app.main:app --host 0.0.0.0 --port 8000
```

浏览器访问：

```text
http://your-server-ip:8000/login
```

如果能打开，说明应用本身正常。

### 6. 配置 systemd 常驻运行

项目里已经附了示例文件：

- [x6-saas.service](/opt/x6_saas/deploy/x6-saas.service)

你可以复制到系统目录：

```bash
sudo cp /opt/x6_saas/deploy/x6-saas.service /etc/systemd/system/x6-saas.service
sudo systemctl daemon-reload
sudo systemctl enable x6-saas
sudo systemctl start x6-saas
sudo systemctl status x6-saas
```

### 7. 配置 nginx

项目里也附了示例：

- [nginx-x6.conf](/opt/x6_saas/deploy/nginx-x6.conf)

复制启用：

```bash
sudo cp /opt/x6_saas/deploy/nginx-x6.conf /etc/nginx/sites-available/x6-saas
sudo ln -s /etc/nginx/sites-available/x6-saas /etc/nginx/sites-enabled/x6-saas
sudo nginx -t
sudo systemctl restart nginx
```

这时推荐访问：

```text
http://your-server-ip/login
```

### 8. 阿里云安全组放行

至少放行：

- `80`
- `443`

如果你还要直接测试 uvicorn，也可以临时放行：

- `8000`

### 9. 域名和 HTTPS

不是必须，但正式给别人用时建议：

1. 注册一个域名
2. 把域名 A 记录解析到你的服务器公网 IP
3. nginx 绑定该域名
4. 用 `certbot` 申请 HTTPS

如果只是你自己或少量客户试用，前期可以直接用公网 IP 访问。

## 覆盖更新服务器版本

如果本地代码改完了，想整包覆盖服务器上的 Web 项目，建议直接打一个更新包，只覆盖这些文件：

- `saas_app/`
- `deploy/`
- `requirements.txt`
- `.env.example`
- `README.md`

不要覆盖服务器上的这些目录或文件：

- `.env`
- `.venv/`
- `instance/`
- `saas_storage/`

### 1. 本地打包

在 Windows PowerShell 里执行：

```powershell
Compress-Archive -Path "E:\PyProject\X6\saas_app","E:\PyProject\X6\deploy","E:\PyProject\X6\requirements.txt","E:\PyProject\X6\.env.example","E:\PyProject\X6\README.md" -DestinationPath "E:\PyProject\X6\x6_release.zip" -Force
```

### 2. 上传到服务器

```powershell
scp "E:\PyProject\X6\x6_release.zip" your-ssh-user@your-server-ip:/opt/x6_saas/
```

如果你实际登录服务器用的不是 `admin`，就把用户名改成你自己的。

### 3. 服务器解压覆盖

```bash
cd /opt/x6_saas
unzip -o x6_release.zip
source .venv/bin/activate
pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
```

### 4. 重启服务

如果你还在手动运行 `uvicorn`，先停掉它，再执行：

```bash
sudo systemctl restart x6-saas
sudo systemctl status x6-saas
```

如果你已经用了 `nginx`，再执行：

```bash
sudo nginx -t
sudo systemctl restart nginx
```

更新完成后，页面入口仍然是：

```text
http://your-server-ip/login
```

如果你暂时还没启用 `nginx`，也可以继续用：

```text
http://your-server-ip:8000/login
```

## 访问前端

有两种方式：

### 方式 1：直接访问 uvicorn

```text
http://your-server-ip:8000/login
```

适合测试阶段。

### 方式 2：通过 nginx 访问

```text
http://your-server-ip/login
```

适合正式运行。

如果后面挂了域名：

```text
http://你的域名/login
```

或者启用 HTTPS 后：

```text
https://你的域名/login
```

## 后续可继续补的能力

- 支付网关
- 异步任务队列
- OSS 文件存储
- MySQL / PostgreSQL 正式库
- 更细的审计日志
- 邮件或短信通知
