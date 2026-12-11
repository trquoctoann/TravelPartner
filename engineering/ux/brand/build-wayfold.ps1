Add-Type -AssemblyName System.Drawing
$ErrorActionPreference = 'Stop'
$brandPath = $PSScriptRoot
$mainPath = 'M 25 39 C 32 39 36 37 40 32 L 50 20 C 54 15 59 13 66 13 L 112 13 C 120 13 122 19 117 25 L 72 77 C 67 83 65 88 65 95 L 65 108 C 65 114 61 118 55 120 C 47 123 41 120 41 113 L 41 94 C 41 85 44 79 50 72 L 77 41 L 47 41 C 55 44 61 49 62 54 C 57 57 53 62 50 68 C 46 63 42 61 35 61 L 27 61 C 16 61 9 56 7 47 C 5 40 11 36 18 38 Z'
$foldPath = 'M 97 13 L 112 13 C 120 13 122 19 117 25 L 103 41 L 73 41 Z'
$svgHead = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" role="img" aria-labelledby="title"><title id="title">TravelPartner Wayfold symbol</title>'
foreach ($variant in @('symbol','monochrome','reversed','app-icon')) {
    $isTile = $variant -eq 'app-icon'
    $fill = if ($variant -in @('reversed','app-icon')) {'#FFFFFF'} else {'#1C1C1C'}
    $fold = if ($variant -eq 'monochrome') {$fill} else {'#FB9441'}
    $tile = if ($isTile) {'<rect width="128" height="128" rx="29" fill="#1C1C1C"/>'} else {''}
    $transform = if ($isTile) {'translate(15 12) scale(.78)'} else {''}
    $svg = $svgHead + $tile + '<g transform="' + $transform + '"><path d="' + $mainPath + '" fill="' + $fill + '"/><path d="' + $foldPath + '" fill="' + $fold + '"/></g></svg>'
    [IO.File]::WriteAllText((Join-Path $brandPath ('travelpartner-wayfold-' + $variant + '.svg')), $svg, [Text.UTF8Encoding]::new($false))
}
function New-VectorPath([string]$definition) {
    $tokens = [regex]::Matches($definition, '[A-Z]|-?\d+(?:\.\d+)?') | ForEach-Object {$_.Value}
    $path = [Drawing.Drawing2D.GraphicsPath]::new()
    $i = 0; $x = 0.0; $y = 0.0
    while ($i -lt $tokens.Count) {
        $op = $tokens[$i++]; switch ($op) {
            'M' {$x=[single]$tokens[$i++];$y=[single]$tokens[$i++];$path.StartFigure()}
            'L' {$nx=[single]$tokens[$i++];$ny=[single]$tokens[$i++];$path.AddLine($x,$y,$nx,$ny);$x=$nx;$y=$ny}
            'C' {$a=[single]$tokens[$i++];$b=[single]$tokens[$i++];$c=[single]$tokens[$i++];$d=[single]$tokens[$i++];$nx=[single]$tokens[$i++];$ny=[single]$tokens[$i++];$path.AddBezier($x,$y,$a,$b,$c,$d,$nx,$ny);$x=$nx;$y=$ny}
            'Z' {$path.CloseFigure()}
        }
    }
    return ,$path
}
$black = [Drawing.ColorTranslator]::FromHtml('#1C1C1C')
$orange = [Drawing.ColorTranslator]::FromHtml('#FB9441')
$bitmap = [Drawing.Bitmap]::new(1024,1024)
$graphics = [Drawing.Graphics]::FromImage($bitmap)
$graphics.SmoothingMode = [Drawing.Drawing2D.SmoothingMode]::AntiAlias
$graphics.Clear([Drawing.Color]::Transparent)
$rounded = [Drawing.Drawing2D.GraphicsPath]::new()
$rounded.AddArc(0,0,464,464,180,90);$rounded.AddArc(560,0,464,464,270,90);$rounded.AddArc(560,560,464,464,0,90);$rounded.AddArc(0,560,464,464,90,90);$rounded.CloseFigure()
$tileBrush = [Drawing.SolidBrush]::new($black)
$graphics.FillPath($tileBrush,$rounded)
$graphics.ScaleTransform(8,8)
$graphics.TranslateTransform(15,12)
$graphics.ScaleTransform(.78,.78)
$main = New-VectorPath $mainPath
$fold = New-VectorPath $foldPath
$graphics.FillPath([Drawing.Brushes]::White,$main)
$orangeBrush = [Drawing.SolidBrush]::new($orange)
$graphics.FillPath($orangeBrush,$fold)
$bitmap.Save((Join-Path $brandPath 'travelpartner-wayfold-app-icon-1024.png'),[Drawing.Imaging.ImageFormat]::Png)
$proof = [Drawing.Bitmap]::new(1000,460)
$pg = [Drawing.Graphics]::FromImage($proof);$pg.SmoothingMode=[Drawing.Drawing2D.SmoothingMode]::AntiAlias;$pg.Clear([Drawing.Color]::White)
$font=[Drawing.Font]::new('Segoe UI',24,[Drawing.FontStyle]::Regular)
$pg.DrawString('TravelPartner / Wayfold',[Drawing.Font]::new('Segoe UI',32),[Drawing.Brushes]::Black,28,20)
$pg.DrawImage($bitmap,28,100,260,260)
$px=340
foreach ($size in @(24,32,48,64,96)) {$pg.DrawImage($bitmap,$px,140,$size,$size);$pg.DrawString([string]$size,[Drawing.Font]::new('Segoe UI',13),[Drawing.Brushes]::Black,$px,250);$px+=$size+28}
$pg.DrawString('Two paths. One journey. / Flat vector refinement',$font,[Drawing.Brushes]::Black,28,394)
$proof.Save((Join-Path $brandPath 'travelpartner-wayfold-proof.png'),[Drawing.Imaging.ImageFormat]::Png)
$pg.Dispose();$proof.Dispose();$graphics.Dispose();$bitmap.Dispose();$main.Dispose();$fold.Dispose();$orangeBrush.Dispose();$font.Dispose();$rounded.Dispose();$tileBrush.Dispose()
