@echo off
setlocal
cd /d "%~dp0"
echo Project 6 - Windows + node4 (Host-only)
echo Start node4 in VirtualBox before using this shortcut.
call "%~dp0Start-Project6.cmd" --host 10.23.45.1 --vm-peer root@10.23.45.14 --data data/vm-live
