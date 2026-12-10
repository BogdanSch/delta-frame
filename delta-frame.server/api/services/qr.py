import qrcode

from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
from api.models import Tool

def render_tool_qr_image(tool: Tool) -> bytes:
    """Render a 300x340 high-contrast PNG QR sticker for a tool."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(tool.qr_code)
    qr.make(fit=True)

    qr_img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    qr_resized = qr_img.resize((260, 260), Image.Resampling.NEAREST)

    canvas = Image.new("RGB", (300, 340), "white")
    canvas.paste(qr_resized, (20, 12))

    draw = ImageDraw.Draw(canvas)
    try:
        code_font = ImageFont.load_default(size=16)
        name_font = ImageFont.load_default(size=13)
    except TypeError:
        code_font = ImageFont.load_default()
        name_font = code_font

    draw.text((150, 286), tool.qr_code, fill="black", font=code_font, anchor="mm")

    label = tool.name if len(tool.name) <= 32 else f"{tool.name[:29]}..."
    draw.text((150, 314), label, fill="black", font=name_font, anchor="mm")

    buffer = BytesIO()
    canvas.save(buffer, format="PNG")
    return buffer.getvalue()
