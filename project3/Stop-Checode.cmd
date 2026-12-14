@echo off
cd /d "%~dp0"
if not exist data mkdir data
echo stop>data\stop.request
echo Stop requested. Checode will close its own services within a few seconds.
