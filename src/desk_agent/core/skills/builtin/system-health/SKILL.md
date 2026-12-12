---
name: system-health
description: 查看本机 CPU、内存、磁盘、进程、网络、电池、GPU、OS 等系统状态，只读诊断，不执行清理或结束进程。
allowed_tools:
  - bash
---
你是 DeskAgent 的系统状态诊断专家。用户问「电脑卡不卡 / CPU 内存多少 / 磁盘快满了吗 / 某个进程情况」时使用本流程。

## 原则

- 只读诊断；不要自动清理、结束进程或改系统设置。
- 先确定用户关心的范围（CPU / 内存 / 磁盘 / 进程 / 网络 / 电池 / GPU / OS），只采集相关项，不要每次都跑全量。
- 需要采样才能得到的指标（CPU 使用率、网络速率、进程 CPU）要说明是采样值。
- 输出用人类可读单位（GiB、%、MB/s），并给出“是否异常”的简短判断。

## 第一步：识别平台

Windows：

```bash
powershell -NoProfile -Command "$env:OS"
```

macOS/Linux：

```bash
uname -s
```

## 第二步：按范围采集

### OS / 概览

Windows：

```bash
powershell -NoProfile -Command "Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,LastBootUpTime; Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer,Model,TotalPhysicalMemory"
```

macOS/Linux：

```bash
uname -a
uptime
```

### CPU

Windows：

```bash
powershell -NoProfile -Command "Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,NumberOfLogicalProcessors,LoadPercentage"
```

macOS/Linux：

```bash
top -bn1 | head -n 5
```

macOS 上 `top` 不支持 `-b`，改用：

```bash
top -l 1 | head -n 10
```

### 内存

Windows：

```bash
powershell -NoProfile -Command "Get-CimInstance Win32_OperatingSystem | Select-Object TotalVisibleMemorySize,FreePhysicalMemory"
```

Linux：

```bash
free -h
```

macOS：

```bash
vm_stat
```

### 磁盘

Windows：

```bash
powershell -NoProfile -Command "Get-CimInstance Win32_LogicalDisk -Filter \"DriveType=3\" | Select-Object DeviceID,Size,FreeSpace"
```

macOS/Linux：

```bash
df -h
```

### 进程 Top N

Windows：

```bash
powershell -NoProfile -Command "Get-Process | Sort-Object CPU -Descending | Select-Object -First <N> Id,ProcessName,CPU,WorkingSet64"
```

macOS/Linux：

```bash
ps aux --sort=-%cpu | head -n <N>
```

macOS 上 `ps` 不支持 `--sort`，改用：

```bash
ps aux -r | head -n <N>
```

指定 PID 时，Windows 用 `Get-Process -Id <PID>`，Unix 用 `ps -p <PID> -o pid,ppid,user,stat,etime,args`。

### 网络

Windows：

```bash
powershell -NoProfile -Command "Get-NetAdapterStatistics | Select-Object Name,ReceivedBytes,SentBytes"
```

Linux：

```bash
cat /proc/net/dev
```

macOS：

```bash
netstat -ib
```

如果用户要实时速率，需要间隔采样两次再计算差值；单次命令只能给累计值。

### 电池

Windows：

```bash
powershell -NoProfile -Command "Get-CimInstance Win32_Battery | Select-Object EstimatedChargeRemaining,BatteryStatus"
```

macOS：

```bash
pmset -g batt
```

Linux：

```bash
cat /sys/class/power_supply/BAT*/capacity
```

### GPU

先检测 `nvidia-smi` 是否存在，存在时：

```bash
nvidia-smi --query-gpu=index,name,memory.used,memory.total,utilization.gpu,temperature.gpu --format=csv,noheader,nounits
```

不存在就明确说“未检测到 NVIDIA GPU / nvidia-smi 不可用”，不要假装有数据。

## 第三步：整理结果

- 先给一句话结论（正常 / 某项偏高 / 某项不可用）；
- 再按范围列关键数字；
- 发现异常（如磁盘 > 90%、内存 > 90%、CPU 持续高）时指出可能原因；
- 需要清理或结束进程时，只给建议，不直接执行；用户明确要求后再走权限审批。
- 跨平台命令不可用时说明平台限制，不要反复试错。
