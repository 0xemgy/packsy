setlocal
cd /d %~dp0


mklink /D ".\tools\cmake_format\" "c:\toolchain\cmake_format\v0.6.13\"
mklink /D ".\tools\cmake\" "c:\toolchain\cmake\v3.26.1\"
mklink /D ".\tools\git\" "c:\toolchain\git\v2.47.1\"
mklink /D ".\tools\ninja\" "c:\toolchain\ninja\v1.11.1\"
mklink /D ".\tools\python\" "c:\toolchain\python\v3.12.3-embed-amd64-cust1\"
