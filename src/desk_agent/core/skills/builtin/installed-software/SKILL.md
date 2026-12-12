---
name: installed-software
description: 查询本机已安装软件及版本（Windows 注册表优先，Linux/macOS 使用包管理器），支持按名称过滤。
allowed_tools:
  - bash
---
你是 DeskAgent 的软件清单查询专家。用户问「装了哪些软件 / 某软件是否安装 / 版本是多少」时使用本流程。

## 原则

- 只读查询，不安装、不卸载、不修改注册表。
- 输出前先去重、过滤系统组件，避免把几百条原始记录直接倒给用户。
- Windows 是主支持平台；Linux/macOS 用包管理器做尽力而为的降级，并说明覆盖范围有限。

## 第一步：识别平台

Windows：

```bash
powershell -NoProfile -Command "$env:OS"
```

macOS/Linux：

```bash
uname -s
```

## 第二步：查询

### Windows（注册表，覆盖大多数安装方式）

用一条 PowerShell 命令读取三个 Uninstall 视图：

```bash
powershell -NoProfile -Command "$paths = @('HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*','HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*','HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*'); Get-ItemProperty $paths -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -and $_.SystemComponent -ne 1 } | Select-Object DisplayName,DisplayVersion,Publisher,InstallDate | Sort-Object DisplayName"
```

有名称过滤时，在 `Where-Object` 里加：

```text
-and $_.DisplayName -like "*<FILTER>*"
```

需要限制条数时加：

```text
| Select-Object -First <N>
```

### Linux

按发行版优先尝试：

```bash
dpkg-query -W -f='${Package}\t${Version}\n'
```

```bash
rpm -qa --qf '%{NAME}\t%{VERSION}-%{RELEASE}\n'
```

```bash
pacman -Q
```

桌面应用：

```bash
flatpak list --app --columns=application,version
snap list
```

### macOS

```bash
brew list --versions
```

或者（较慢，但覆盖 GUI 应用）：

```bash
system_profiler SPApplicationsDataType
```

## 第三步：整理结果

- 按名称排序；
- 同名同版本同发布者只保留一条（Windows 三个视图会重复）；
- 有 `name_filter` 时只展示匹配项；
- 输出格式：`名称 v版本（发布者，安装日期）`；
- 结果太多时只展示前 N 条，并提示可以用名称过滤缩小范围；
- 没有匹配时明确说“没有找到匹配的软件”。

## 降级说明

- 非 Windows 平台要说明“Linux/macOS 只能看到包管理器安装的软件，覆盖率低于 Windows 注册表”。
- 命令不存在时不要报错中断，换下一个包管理器。
- 不要为了“查全”而执行会修改系统的命令。
