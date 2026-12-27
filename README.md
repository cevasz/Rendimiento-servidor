# Rendimiento del servidor

Mide durante un minuto un equipo que hace de servidor y escribe un reporte HTML con lo que
importa: procesador, memoria, disco, red, temperaturas, contenedores Docker y un
diagnóstico en lenguaje claro.

No instala nada: en Linux lee `/proc` y `/sys` con Python 3; en Windows consulta CIM/WMI.

## Linux

```bash
python3 rendimiento.py                      # mide 60 s y guarda el reporte
python3 rendimiento.py -s 120 -o rep.html   # duración y archivo de salida
python3 rendimiento.py --servir 8090        # tablero en vivo en http://localhost:8090
python3 rendimiento.py --servir 8090 --red  # lo abre a toda la red local
```

`--red` no pide contraseña: cualquiera en la misma red vería los procesos y las IP del equipo.

## Windows

```powershell
powershell -ExecutionPolicy Bypass -File rendimiento-windows.ps1
powershell -ExecutionPolicy Bypass -File rendimiento-windows.ps1 -Segundos 120 -Salida C:\reporte.html
```

Los reportes incluyen el nombre del equipo, sus IP y los programas abiertos; por eso el
repositorio los ignora.

## Licencia

[MIT](LICENSE).
