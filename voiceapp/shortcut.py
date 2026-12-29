"""Makes the icon and the desktop shortcut. Run once:  python -m voiceapp.shortcut"""
import os
import subprocess
import sys

from .settings import APP


def make_icon():
    from PIL import Image, ImageDraw
    big = Image.new("RGBA", (1024, 1024))
    draw = ImageDraw.Draw(big)
    draw.rounded_rectangle((40, 40, 984, 984), 230, fill="#b3502f")
    for x, tall in ((252, 200), (382, 440), (512, 640), (642, 360), (772, 160)):
        draw.rounded_rectangle((x - 38, 512 - tall // 2, x + 38, 512 + tall // 2), 38, fill="white")
    big.resize((256, 256), Image.LANCZOS).save(APP / "web" / "icon.png")
    big.resize((256, 256), Image.LANCZOS).save(APP / "web" / "icon.ico", sizes=[(s, s) for s in (16, 32, 48, 256)])


def make_shortcut():
    quote = lambda text: "'" + str(text).replace("'", "''") + "'"
    python = os.path.join(sys.prefix, "Scripts", "pythonw.exe")
    subprocess.run(["powershell", "-NoProfile", "-Command", "; ".join([
        "$desktop = [Environment]::GetFolderPath('Desktop')",
        "$link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desktop 'My Voice App.lnk'))",
        f"$link.TargetPath = {quote(python)}",
        f"$link.Arguments = {quote(chr(34) + str(APP / 'start.pyw') + chr(34))}",
        f"$link.WorkingDirectory = {quote(APP)}",
        f"$link.IconLocation = {quote(APP / 'web' / 'icon.ico')}",
        "$link.Description = 'Turn text into speech on this computer'",
        "$link.Save()", "Write-Output $link.FullName"])], check=True)


if __name__ == "__main__":
    make_icon()
    make_shortcut()
