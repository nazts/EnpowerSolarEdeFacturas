# -*- coding: utf-8 -*-
"""Genera el PDF con el plan de limpieza del servidor Windows/WSL."""
from reportlab.lib import colors
from reportlab.lib.enums import TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (KeepTogether, PageBreak, Paragraph, Spacer,
                                Table, TableStyle)

VERDE = colors.HexColor("#1F7A4D")
DORADO = colors.HexColor("#C98A1E")
ROJO = colors.HexColor("#A8321F")
GRIS = colors.HexColor("#555555")
CLARO = colors.HexColor("#F2F4F1")
BORDE = colors.HexColor("#D5DAD3")

OUT = r"C:\Users\Luis Martinez\Downloads\Plan-limpieza-servidor-Enpower.pdf"

ss = getSampleStyleSheet()
H1 = ParagraphStyle("H1", parent=ss["Heading1"], fontName="Helvetica-Bold",
                    fontSize=17, textColor=VERDE, spaceAfter=4, leading=21)
H2 = ParagraphStyle("H2", parent=ss["Heading2"], fontName="Helvetica-Bold",
                    fontSize=12.5, textColor=DORADO, spaceBefore=14, spaceAfter=6,
                    leading=16)
H3 = ParagraphStyle("H3", parent=ss["Heading3"], fontName="Helvetica-Bold",
                    fontSize=10.5, textColor=VERDE, spaceBefore=8, spaceAfter=3,
                    leading=13)
P = ParagraphStyle("P", parent=ss["BodyText"], fontName="Helvetica", fontSize=9.5,
                   leading=13.5, alignment=TA_JUSTIFY, spaceAfter=5)
BUL = ParagraphStyle("BUL", parent=P, leftIndent=12, bulletIndent=3, spaceAfter=2)
COD = ParagraphStyle("COD", parent=ss["Code"], fontName="Courier-Bold", fontSize=8,
                     leading=10.5, textColor=colors.HexColor("#14301F"),
                     backColor=CLARO, borderPadding=5, leftIndent=6,
                     spaceBefore=3, spaceAfter=7)
ALERTA = ParagraphStyle("ALERTA", parent=P, fontSize=9.5, textColor=ROJO,
                        fontName="Helvetica-Bold", spaceAfter=4)
NOTA = ParagraphStyle("NOTA", parent=P, fontSize=8.5, textColor=GRIS)


def cmd(texto):
    """Bloque de comando monoespaciado."""
    return Paragraph(texto.replace("\n", "<br/>"), COD)


def bullets(items):
    return [Paragraph(t, BUL, bulletText="•") for t in items]


def tabla(cabeceras, filas, anchos):
    datos = [[Paragraph(f"<b>{c}</b>", P) for c in cabeceras]]
    for f in filas:
        datos.append([Paragraph(str(c), P) for c in f])
    t = Table(datos, colWidths=anchos, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), CLARO),
        ("TEXTCOLOR", (0, 0), (-1, 0), VERDE),
        ("GRID", (0, 0), (-1, -1), 0.4, BORDE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return t


def portada_encabezado(canvas, doc):
    canvas.saveState()
    canvas.setFillColor(VERDE)
    canvas.rect(0, A4[1] - 14 * mm, A4[0], 14 * mm, stroke=0, fill=1)
    canvas.setFillColor(colors.white)
    canvas.setFont("Helvetica-Bold", 10)
    canvas.drawString(18 * mm, A4[1] - 9 * mm, "ENPOWER SOLAR  ·  Plan de respuesta a incidente")
    canvas.setFillColor(DORADO)
    canvas.setFont("Helvetica", 8)
    canvas.drawRightString(A4[0] - 18 * mm, A4[1] - 9 * mm, "Documento interno")
    canvas.setStrokeColor(BORDE)
    canvas.line(18 * mm, 12 * mm, A4[0] - 18 * mm, 12 * mm)
    canvas.setFillColor(GRIS)
    canvas.setFont("Helvetica", 7.5)
    canvas.drawString(18 * mm, 8 * mm, "Servidor Windows + WSL · Limpieza y rotacion de credenciales")
    canvas.drawRightString(A4[0] - 18 * mm, 8 * mm, f"Pagina {doc.page}")
    canvas.restoreState()


historia = []

# ---------------- Portada / resumen ----------------
historia.append(Paragraph("Limpieza del servidor tras instalar software crackeado", H1))
historia.append(Paragraph(
    "Guia paso a paso para retirar Adobe Acrobat craqueado del servidor Windows, "
    "verificar si quedo algo instalado, y rotar todas las credenciales que estuvieron "
    "expuestas. El servidor corre <b>Windows + WSL</b> y aloja el proyecto "
    "EnpowerSolarEdeFacturas.", P))
historia.append(Spacer(1, 4))

historia.append(Paragraph("Resumen de la situacion", H2))
historia.append(tabla(
    ["Hallazgo", "Estado"],
    [["Adobe Acrobat instalado desde fuente crackeada", "Origen del problema"],
     ["Bot @EnpowerSolarBot renombrado a &quot;Void Pro · Smart Search &amp; Telegram DB 2026&quot;",
      "Token de Telegram comprometido"],
     ["Login de Livoltek bloqueado (password.verify.code.error)", "Posible rotacion de clave necesaria"],
     ["Credenciales en .env (Noor, Supabase, Telegram, Livoltek)", "Deben darse por filtradas"],
     ["WSL expone el proyecto en /mnt/c y Windows accede a \\\\wsl$", "Superficie cruzada"]],
    [95 * mm, 65 * mm]))

historia.append(Paragraph(
    "Regla de oro: desinstalar la aplicacion <b>no</b> garantiza que el equipo quede limpio. "
    "Los cracks suelen dejar un segundo componente que persiste.", ALERTA))
historia.append(Paragraph(
    "Nota: este documento no reproduce credenciales. Toda clave debe rotarse en el sistema "
    "de origen, nunca copiarse a este archivo.", NOTA))

historia.append(PageBreak())

# ---------------- Paso 0 ----------------
historia.append(Paragraph("Paso 0 · Antes de tocar nada", H2))
for p in bullets([
    "Desconectar la red del servidor (o dejarla solo en red local) mientras se hace la revision.",
    "Copiar la carpeta <b>data/</b> y el archivo <b>.env</b> a un pendrive o a otro equipo. "
    "Se necesitaran despues, aunque todas las claves se van a rotar.",
    "No cambiar ninguna contrasena desde este equipo. Usar otro ordenador limpio.",
    "Anotar la fecha y hora de inicio de la revision.",
]):
    historia.append(p)

historia.append(Paragraph("Cerrar procesos de Adobe", H3))
historia.append(cmd('Get-Process | Where-Object {$_.Name -like "*acrobat*" -or '
                    '$_.Name -like "*adobe*"} | Stop-Process -Force'))

# ---------------- Paso 1 ----------------
historia.append(Paragraph("Paso 1 · Desinstalar Adobe Acrobat", H2))
historia.append(Paragraph(
    "Primero identificar exactamente que hay instalado y con que comando se desinstala:", P))
historia.append(cmd('Get-ItemProperty HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\* |\n'
                    '  Where-Object {$_.DisplayName -like "*Acrobat*" -or $_.DisplayName -like "*Adobe*"} |\n'
                    '  Select-Object DisplayName, UninstallString'))
historia.append(Paragraph(
    "Desinstalar desde <b>Configuracion &gt; Aplicaciones</b>, o ejecutar el UninstallString que "
    "haya salido en el paso anterior. Cerrar tambien la sesion de Adobe en el navegador.", P))

# ---------------- Paso 2 ----------------
historia.append(Paragraph("Paso 2 · Buscar lo que el desinstalador no elimina", H2))
historia.append(Paragraph(
    "El desinstalador solo quita el programa oficial. Los cracks dejan archivos, servicios y "
    "tareas programadas. Ejecutar cada bloque y revisar la salida.", P))

historia.append(Paragraph("2.1 Arranques automaticos (autoruns)", H3))
historia.append(cmd('Get-ItemProperty "HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run"\n'
                    'Get-ItemProperty "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run"'))

historia.append(Paragraph("2.2 Tareas programadas que no son de Microsoft", H3))
historia.append(cmd('Get-ScheduledTask | Where-Object {$_.TaskPath -notlike "\\Microsoft\\*"} |\n'
                    '  Select-Object TaskName, TaskPath, State'))

historia.append(Paragraph("2.3 Servicios fuera de la carpeta Windows", H3))
historia.append(cmd('Get-CimInstance Win32_Service |\n'
                    '  Where-Object {$_.PathName -notlike "*\\Windows\\*"} |\n'
                    '  Select-Object Name, PathName, State, StartMode'))

historia.append(Paragraph("2.4 DLLs modificadas recientemente en la carpeta de Adobe", H3))
historia.append(cmd('Get-ChildItem "C:\\Program Files\\Adobe" -Recurse -Include *.dll '
                    '-ErrorAction SilentlyContinue |\n'
                    '  Where-Object {$_.LastWriteTime -gt (Get-Date).AddDays(-60)} |\n'
                    '  Select-Object FullName, LastWriteTime, Length'))

historia.append(Paragraph("2.5 Archivo hosts (los cracks lo modifican para bloquear la verificacion)", H3))
historia.append(cmd('type C:\\Windows\\System32\\drivers\\etc\\hosts'))

historia.append(Paragraph("2.6 Ejecutables recientes en carpetas temporales", H3))
historia.append(cmd('Get-ChildItem "$env:TEMP","$env:PUBLIC\\Documents" -Recurse -Include '
                    '*.exe,*.dll -ErrorAction SilentlyContinue |\n'
                    '  Where-Object {$_.LastWriteTime -gt (Get-Date).AddDays(-30)} |\n'
                    '  Select-Object FullName, LastWriteTime'))

historia.append(PageBreak())

# ---------------- Paso 3 ----------------
historia.append(Paragraph("Paso 3 · Escaneo de seguridad", H2))
historia.append(cmd('Start-MpScan -ScanType FullScan\n'
                    'Get-MpThreatDetection | Select-Object ThreatID, InitialDetectionTime, Resources'))
historia.append(Paragraph(
    "El escaneo completo puede tardar mas de una hora. Si <b>Get-MpThreatDetection</b> devuelve "
    "algo, anotar el ThreatID y la ruta del recurso antes de permitir que Defender lo elimine.", P))

historia.append(Paragraph("Paso 4 · Revisar accesos al servidor", H2))
historia.append(tabla(
    ["Verificacion", "Comando"],
    [["Sesiones abiertas", "query user"],
     ["Usuarios locales", "net user"],
     ["Miembros de Administradores", 'Get-LocalGroupMember -Group "Administradores"'],
     ["Claves SSH autorizadas", "type $env:USERPROFILE\\.ssh\\authorized_keys"],
     ["Conexiones establecidas", "Get-NetTCPConnection -State Established"],
     ["Logins fallidos (4625)", "Get-WinEvent -FilterHashtable @{LogName='Security';ID=4625} -MaxEvents 30"]],
    [42 * mm, 118 * mm]))

historia.append(Paragraph("Revisar WSL", H3))
historia.append(cmd('who\nlast -50\ncat ~/.ssh/authorized_keys\n'
                    'ss -tupn | grep -v 127.0.0.1\ntail -100 ~/.bash_history'))

# ---------------- Paso 5 ----------------
historia.append(Paragraph("Paso 5 · Rotar credenciales (obligatorio)", H2))
historia.append(Paragraph(
    "Aunque no se encuentre nada en los pasos anteriores, todas las claves que estuvieron en el "
    "servidor deben considerarse filtradas. Rotarlas desde un equipo limpio.", P))
historia.append(tabla(
    ["Servicio", "Accion", "Donde"],
    [["Telegram", "Revocar token del bot", "BotFather &gt; /mybots &gt; API Token &gt; Revoke"],
     ["Telegram", "Corregir nombre del bot", "BotFather &gt; /setname"],
     ["Livoltek", "Cambiar contrasena", "Portal, desde otro equipo"],
     ["Noor / Weco", "Cambiar contrasena", "Portal o app"],
     ["Supabase", "Rotar clave de base de datos", "Panel de Supabase &gt; Settings &gt; Database"],
     ["GitHub", "Revocar tokens de acceso", "Settings &gt; Developer settings &gt; Tokens"],
     ["Servidor", "Cambiar clave de acceso", "Usuario del sistema"]],
    [30 * mm, 55 * mm, 75 * mm]))

historia.append(Paragraph(
    "Despues de rotar, actualizar el archivo .env en el servidor con los valores nuevos y "
    "reiniciar el servicio.", P))
historia.append(cmd('chmod 600 .env\nsudo systemctl restart enpowersolar'))

historia.append(PageBreak())

# ---------------- Decision ----------------
historia.append(Paragraph("Paso 6 · Decidir: limpiar o reinstalar", H2))
historia.append(Paragraph(
    "Si en el Paso 2 aparece cualquiera de estas tres cosas, la limpieza manual no es suficiente:", P))
for p in bullets([
    "Un usuario del sistema que no se creo.",
    "Una clave SSH en <b>authorized_keys</b> que no es propia.",
    "Un servicio o tarea programada desconocida con acceso a <b>/root</b>, <b>.env</b> o la carpeta del proyecto.",
]):
    historia.append(p)

historia.append(tabla(
    ["Escenario", "Accion recomendada"],
    [["No aparece nada raro y Defender no detecto nada",
      "Limpieza + rotacion de credenciales + monitoreo por una semana"],
     ["Aparece algo de la lista de arriba",
      "Reinstalar Windows y WSL desde cero"],
     ["La maquina maneja datos de clientes (facturas, NIC, contratos)",
      "Reinstalar. El riesgo no compensa"]],
    [75 * mm, 85 * mm]))

historia.append(Paragraph("Procedimiento de reinstalacion (si aplica)", H3))
for p in bullets([
    "Respaldar solo el codigo: el proyecto ya esta en GitHub, clonar desde ahi.",
    "No copiar carpetas de usuario, ni Descargas, ni AppData.",
    "Reinstalar Windows desde medios oficiales (no recuperacion del fabricante).",
    "Instalar WSL con <b>wsl --install</b>.",
    "Clonar el repositorio y crear un <b>.env</b> nuevo con las credenciales ya rotadas.",
    "Verificar que no existan usuarios ni claves SSH heredadas.",
]):
    historia.append(p)

# ---------------- Anexo ----------------
historia.append(Paragraph("Anexo · Aislar software sospechoso", H2))
historia.append(Paragraph(
    "Si aun asi se necesita ejecutar la aplicacion, usar <b>Windows Sandbox</b>: se destruye al "
    "cerrarse y no deja rastro en el sistema.", P))
historia.append(cmd('Enable-WindowsOptionalFeature -Online -FeatureName '
                    '"Containers-DisposableClientVM" -All'))
historia.append(Paragraph("Crear un archivo <b>app.wsb</b> con este contenido:", P))
historia.append(cmd('<Configuration>\n'
                    '  <Networking>Disable</Networking>\n'
                    '  <MappedFolders>\n'
                    '    <MappedFolder>\n'
                    '      <HostFolder>C:\\CarpetaTemporal</HostFolder>\n'
                    '      <SandboxFolder>C:\\App</SandboxFolder>\n'
                    '      <ReadOnly>true</ReadOnly>\n'
                    '    </MappedFolder>\n'
                    '  </MappedFolders>\n'
                    '</Configuration>'))
historia.append(Paragraph(
    "Nunca mapear dentro del sandbox: la carpeta del usuario, <b>.env</b>, <b>.ssh</b>, "
    "<b>\\\\wsl$</b> ni Descargas. Con red desactivada y carpeta de solo lectura.", P))

historia.append(Spacer(1, 8))
historia.append(Paragraph(
    "Documento generado como guia operativa interna. Los comandos deben ejecutarse con "
    "PowerShell como Administrador (Windows) o bash (WSL), segun se indique.", NOTA))

if __name__ == "__main__":
    from reportlab.platypus import SimpleDocTemplate
    doc = SimpleDocTemplate(OUT, pagesize=A4,
                            leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=20 * mm, bottomMargin=16 * mm,
                            title="Plan de limpieza del servidor - Enpower Solar",
                            author="Enpower Solar")
    doc.build(historia, onFirstPage=portada_encabezado, onLaterPages=portada_encabezado)
    print("PDF generado:", OUT)
