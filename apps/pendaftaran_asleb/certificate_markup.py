import base64
import html
import re
from html.parser import HTMLParser


DEFAULT_HTML = '''<main class="certificate">
  <table class="brand"><tr><td>UNIVERSITAS TRISAKTI</td><td align="right">FTI</td></tr></table>
  <h1>{{judul}}</h1>
  <p class="number">Nomor: {{nomor_sertifikat}}</p>
  <p class="intro">{{pengantar}}</p>
  <h2>{{nama}}</h2>
  <p class="nim">{{nim}}</p>
  <p class="description">{{keterangan}}</p>
  <p class="course">{{mata_kuliah}}<br>{{periode}}</p>
  <footer>
    <div class="signer"><p>{{jabatan_kajur}}</p><img src="{{ttd_kajur}}" alt=""><strong>{{nama_kajur}}</strong></div>
    <div class="signer"><p>Kepala {{laboratorium}}</p><img src="{{ttd_kepala_lab}}" alt=""><strong>{{nama_kepala_lab}}</strong></div>
  </footer>
</main>'''

DEFAULT_CSS = '''@page { size: A4 landscape; margin: 0; }
body { margin: 0; font-family: Arial, sans-serif; color: #173579; }
.certificate { padding: 10mm 16mm; text-align: center; background: white; }
.brand { width: 100%; background-color: #173579; color: white; font-size: 15pt; font-weight: bold; letter-spacing: 1px; }
.brand td { padding: 5mm 8mm; }
h1 { font-size: 34pt; margin: 8mm 0 1mm; }
.number { font-size: 10pt; margin: 0; }
.intro { font-size: 14pt; margin: 7mm 0 0; }
h2 { font-size: 30pt; margin: 9mm 0 2mm; }
.nim { font-size: 15pt; margin: 0; }
.description { font-size: 15pt; font-weight: bold; margin: 9mm 0 0; }
.course { font-size: 13pt; line-height: 1.5; margin: 3mm 0 0; }
footer { margin: 16mm 8% 0; display: flex; justify-content: space-between; }
.signer { width: 42%; text-align: center; font-size: 10pt; }
.signer p { margin: 0; min-height: 10mm; }
.signer img { display: block; width: 45mm; height: 17mm; margin: 0 auto; }
.signer strong { display: block; border-top: 1px solid #173579; padding-top: 1mm; }
'''

TOKENS = {
    'judul', 'nomor_sertifikat', 'pengantar', 'nama', 'nim', 'keterangan',
    'mata_kuliah', 'periode', 'jabatan_kajur', 'nama_kajur', 'ttd_kajur',
    'laboratorium', 'nama_kepala_lab', 'kepala_lab', 'ttd_kepala_lab', 'latar', 'background_sertifikat',
    'tahun_akademik', 'semester_akademik', 'semester',
}
TOKEN_PATTERN = re.compile(r'{{\s*([a-zA-Z_][a-zA-Z_0-9]*)\s*}}')
STYLE_PATTERN = re.compile(r'<style\s*>(.*?)</style\s*>', re.IGNORECASE | re.DOTALL)
CSS_BACKGROUND_PATTERN = re.compile(
    r'url\s*\(\s*([\'\"]?)\s*{{\s*(?:latar|background_sertifikat)\s*}}\s*\1\s*\)',
    re.IGNORECASE,
)


def combine_certificate_code(markup, stylesheet):
    return f'<style>\n{stylesheet.strip()}\n</style>\n\n{markup.strip()}'


def academic_period_labels(period):
    if period.semester == 1:
        return f'{period.tahun - 1}/{period.tahun}', 'Genap'
    return f'{period.tahun}/{period.tahun + 1}', 'Ganjil'


def split_certificate_code(code):
    matches = list(STYLE_PATTERN.finditer(code))
    if len(matches) != 1:
        raise ValueError('Kode sertifikat harus memiliki tepat satu blok <style>...</style>.')
    match = matches[0]
    stylesheet = match.group(1).strip()
    markup = (code[:match.start()] + code[match.end():]).strip()
    markup = re.sub(r'<!doctype\s+html\s*>', '', markup, flags=re.IGNORECASE)
    markup = re.sub(r'</?(?:html|head|body)(?:\s[^>]*)?>', '', markup, flags=re.IGNORECASE).strip()
    markup = re.sub(r'<meta\s+charset\s*=\s*["\']?utf-?8["\']?\s*/?>', '', markup, flags=re.IGNORECASE)
    markup = re.sub(r'<meta\s+name\s*=\s*["\']viewport["\']\s+content\s*=\s*["\'][^"\']*["\']\s*/?>', '', markup, flags=re.IGNORECASE)
    markup = re.sub(r'<title\b[^>]*>.*?</title\s*>', '', markup, flags=re.IGNORECASE | re.DOTALL).strip()
    if not markup or not stylesheet:
        raise ValueError('HTML dan CSS tidak boleh kosong.')
    return markup, stylesheet


class _SafeMarkupParser(HTMLParser):
    forbidden = {'script', 'style', 'iframe', 'object', 'embed', 'link', 'meta', 'base', 'form', 'input', 'button', 'svg'}
    allowed_attributes = {
        'class', 'id', 'alt', 'title', 'width', 'height', 'align', 'valign',
        'colspan', 'rowspan', 'border', 'cellpadding', 'cellspacing', 'src',
    }

    def handle_starttag(self, tag, attrs):
        if tag in self.forbidden:
            raise ValueError(f'Elemen HTML <{tag}> tidak diizinkan.')
        for name, value in attrs:
            if name not in self.allowed_attributes:
                raise ValueError(f'Atribut HTML {name} tidak diizinkan.')
            if name == 'src' and (tag != 'img' or value not in {'{{ttd_kajur}}', '{{ttd_kepala_lab}}', '{{latar}}', '{{background_sertifikat}}'}):
                raise ValueError('Gambar eksternal tidak diizinkan.')

    handle_startendtag = handle_starttag


def validate_certificate_markup(markup, stylesheet):
    for token in TOKEN_PATTERN.findall(markup):
        if token not in TOKENS:
            raise ValueError(f'Placeholder {{{{{token}}}}} tidak dikenal.')
    if '{{' in TOKEN_PATTERN.sub('', markup) or '}}' in TOKEN_PATTERN.sub('', markup):
        raise ValueError('Format placeholder tidak valid.')
    parser = _SafeMarkupParser()
    parser.feed(markup)
    css_without_backgrounds = CSS_BACKGROUND_PATTERN.sub('', stylesheet)
    if re.search(r'@import\b|@font-face\b|url\s*\(', css_without_backgrounds, re.IGNORECASE):
        raise ValueError('CSS tidak boleh mengambil aset eksternal.')
    css_tokens = TOKEN_PATTERN.findall(css_without_backgrounds)
    if css_tokens:
        raise ValueError(
            f'Placeholder CSS {{{{{css_tokens[0]}}}}} tidak didukung. '
            'Untuk gambar latar, gunakan url("{{background_sertifikat}}").'
        )
    css_without_literals = re.sub(r'(["\']){{\1', '', css_without_backgrounds)
    if '{{' in css_without_literals or '}}' in css_without_literals:
        raise ValueError('Format placeholder CSS tidak valid. Untuk gambar latar, gunakan url("{{background_sertifikat}}").')
    if re.search(r'</\s*style\b|<\s*script\b', stylesheet, re.IGNORECASE):
        raise ValueError('CSS tidak valid.')
    if 'expression(' in stylesheet.lower():
        raise ValueError('CSS tidak valid.')
    for required in ('nama', 'nim', 'nomor_sertifikat', 'mata_kuliah'):
        if not re.search(r'{{\s*' + required + r'\s*}}', markup):
            raise ValueError(f'Placeholder {{{{{required}}}}} wajib ada.')
    if not re.search(r'{{\s*periode\s*}}', markup) and not all(
        re.search(r'{{\s*' + token + r'\s*}}', markup)
        for token in ('tahun_akademik', 'semester')
    ):
        raise ValueError('Placeholder {{periode}} atau {{tahun_akademik}} dan {{semester}} wajib ada.')


def image_data_url(field):
    if not field:
        return ''
    with field.open('rb') as source:
        content = source.read()
    mime = 'image/png' if content.startswith(b'\x89PNG') else 'image/jpeg'
    return f'data:{mime};base64,{base64.b64encode(content).decode()}'


def render_markup(markup, values):
    return TOKEN_PATTERN.sub(lambda match: html.escape(str(values[match.group(1)]), quote=True), markup)


def render_stylesheet(stylesheet, values):
    return TOKEN_PATTERN.sub(lambda match: values[match.group(1)], stylesheet)
