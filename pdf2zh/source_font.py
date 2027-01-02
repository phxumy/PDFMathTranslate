"""Recover source font text from authoritative embedded encoding evidence."""

import hashlib
import json
import re
import unicodedata
from io import BytesIO

from fontTools.cffLib import CFFFontSet
from fontTools.pens.recordingPen import RecordingPen
from fontTools.ttLib import TTFont
from pdfminer.cmapdb import CMapParser, FileUnicodeMap
from pdfminer.encodingdb import name2unicode
from pdfminer.pdftypes import dict_value, stream_value
from pdfminer.psparser import literal_name

from pdf2zh.glyphs import MATH_LETTER
from pdf2zh.verified_ttf import restore_verified_ttf, verified_ttf_map

# A few legacy math subsets expose Latin names and WinAnsi codes even
# though the glyphs are Greek. Match the actual glyph outline independently
# of font prefix, document name, glyph order and text surrounding a number.
# A normal Latin m in the same paragraph must never become a micro prefix.
_VERIFIED_OUTLINES = {
    ("m", 562, "8017d77682c1f0d66a7be97a"): "μ",
    ("a", 572, "64bb4aceabea033e115eb13e"): "α",
    ("b", 552, "2ea488fdcc24bf29f84ca3d0"): "β",
    ("D", 687, "5525cc61a3380b4305621601"): "Δ",
    ("e", 750, "456baa85751629f5464feb83"): "–",
    ("C22", 500, "f1d06a0196a7f3cc6845f7c8"): "¯",
}


_MATH_OUTLINES = {
    # Empty-differences CFF fonts used in older mathematical journals.
    ("ampersand", 996, "95c2695932690e359fbabea6"): "√2",
    ("arrowboth", 1000, "1515f09b36cf8a8835f1efe0"): "↔",
    ("arrowright", 1000, "94b0b7f02162c231bbc7cbf3"): "→",
    ("L20881", 444, "b521c6d5fcbf2e3ecf1528f4"): "√",
    ("H11001", 833, "d2144f75940647160fd615fc"): "+",
    ("H11005", 833, "b36b7b2a86f594de333809b4"): "=",
    ("H21739", 1000, "5a8f8c87572a054a0d0b9969"): "↦",
    ("H6036", 556, "768cad8b6790ddc61751e79d"): "ℏ",
    ("H9016", 778, "7199be0d260079042b80c8b0"): "Π",
    ("H9251", 611, "80716629108e88a75d19b012"): "α",
    ("H9252", 611, "f160fa460449705308b76646"): "β",
    ("H9254", 500, "3d414a9a6f0e1e7cd9050659"): "δ",
    ("H9262", 667, "855acd6c733420d6213bc749"): "μ",
    ("H9267", 500, "ea6fd034b508c76d9abc826b"): "ρ",
    ("H9274", 611, "01d51ea8f8f9054fad8928b0"): "ψ",
    ("H11011", 833, "45d194c5ba6e7d8aba9602cd"): "∼",
    ("H11015", 833, "e33785040f843143b86585b1"): "≈",
    ("H11509", 444, "2d93923cfbdec090421a24f9"): "∂",
    ("H20848", 500, "4178ba6157dcad975e7860b4"): "∫",
    ("H20849", 333, "a3f53ab312b272f794c6fe88"): "(",
    ("H20850", 333, "b08143c3285bd1454901a069"): ")",
    ("H20851", 333, "6435741b74412ae757b3dbf5"): "[",
    ("H20852", 333, "cbcae2d5b7cd095daecac042"): "]",
    ("H20855", 333, "d1de7313cef9d0e6c0857445"): "⟨",
    ("H20856", 333, "a422659a94acab5e24536b56"): "⟩",
    ("H20858", 667, "0cb67cd8c9cedef3baf7ac3e"): "∑",
    ("H20863", 667, "e155a79e1baf44c41fd460b1"): "∏",
    # Greek typesetter alphabet encoded as Latin letters in WinAnsi.
    ("T", 500, "610b28d8d2865e9ec25eac36"): "±",
    ("D", 593, "59dc72ec9832ec5d823f9150"): "Δ",
    ("G", 583, "a43c08509fb3d4a346619409"): "Γ",
    ("a", 552, "271d8bbf0754b55c9c973009"): "α",
    ("d", 468, "2746be270783efcb7f4addc6"): "δ",
    ("f", 479, "71e58062947e23c825131a5b"): "ϕ",
    ("k", 541, "d5a8eebdc051a3133371d58d"): "κ",
    ("l", 500, "cdb9ac1088075b50b4472c54"): "λ",
    ("m", 510, "701e0d2971d952c5583cfa94"): "μ",
    ("p", 500, "28d3b55111fdf7b6dd7e0e2d"): "π",
    ("s", 541, "4d9518b8b2af3528d73a5568"): "σ",
    ("t", 385, "dfea02cf42c2e9a32d321d1b"): "τ",
    ("w", 625, "99ac13e356bb1f84588f900c"): "ω",
    ("DoubleCapZ", 750, "93b115f932fc33e07efd8b09"): "ℤ",
    # Verified Computer Modern, MnSymbol and MathTime glyph variants.
    ("pi", 570, "dd7917aeac07980c07289b4a"): "π",
    ("tau", 437, "3f590a92caa44b6791e8c4f6"): "τ",
    ("alpha", 639, "df659187f605b8a5d6fca5dc"): "α",
    ("comma", 277, "81d461c3f257de413ca18cff"): ",",
    ("omega", 622, "d86556c4d8bad7318d9dd385"): "ω",
    ("slash", 500, "226ee7caa77e921cc283e06d"): "/",
    ("theta", 469, "9f0509795f62b7fe99d85b2c"): "θ",
    ("period", 277, "4af566fe02b8143d49f165f4"): ".",
    ("epsilon1", 405, "bc4c542dce35c1b439661344"): "ϵ",
    ("bar", 379, "ce2787604600aa36505f763e"): "|",
    ("minus", 962, "0738a2c1e49fed26790296ea"): "−",
    ("angbracketright", 509, "ae1963774988b5f465649246"): "⟩",
    ("asteriskmath", 638, "5f3fcea1b290bd6fc9e0a6eb"): "∗",
    ("tildewide", 1888.888916015625, "680941685d27be8bc3928d52"): "˜",
    ("tildewider", 2333.333251953125, "2b44bb7dd6d0c41e3b7af12d"): "˜",
    ("bar", 286, "52e170a8275c8d77f1fe5109"): "|",
    ("plus", 780, "fe148571f302ae73a2c36b43"): "+",
    ("equal", 780, "aa69084fae7fccaf3ed7147f"): "=",
    ("minus", 780, "d1864c5e8ef24d9c9e2b1e42"): "−",
    ("prime", 270, "0b9e83125b17c20c4bb8f7c2"): "′",
    ("bardbl", 498, "6246c7ea6c68502addbcf5f0"): "‖",
    ("angbracketleft", 367, "f2d395ad6d8128310716b3f2"): "⟨",
    ("angbracketright", 367, "c4862e8af9f19b5f291d2de5"): "⟩",
    ("asteriskmath", 521, "fbbce38bd0fba26f8939d121"): "∗",
    ("bracketleft", 333, "ec711a69502f639369000be3"): "[",
    ("bracketright", 333, "9665fe1a4a1423bf1a4900d7"): "]",
    ("element", 629, "e72168aeddbb19c9843e0294"): "∈",
    ("infinity", 1021, "3bfbb1cf22493c7ca0a4c961"): "∞",
    ("multiply", 784, "b1a2653079eb20d274f53bd8"): "×",
    ("plusminus", 780, "9412585f2915dec5101c5b02"): "±",
    ("radical", 846, "cf1add62a72eccade7938560"): "√",
    ("equal", 547, "b6b727473cf6d1585677526e"): "=",
    ("bracketleft", 390, "df842dac47053d5a18511f59"): "[",
    ("bracketright", 390, "c8f31184f57cbc73dfd2816a"): "]",
    ("parenleft", 446, "52a60763a383fc1c6758904b"): "(",
    ("parenright", 446, "a1548abd93a75744a38b9eda"): ")",
    ("slash.left", 418, "781882b897f55a0d889ae4e4"): "/",
    ("plus", 658, "48bda0b26628d387a119c477"): "+",
    ("minus", 658, "03d5adedd5883cbbaad6990b"): "−",
    ("asteriskmath", 617, "b43029ba1a5c19bc545e01b8"): "∗",
    ("element", 484, "33f42613edeeb928d2bcd4da"): "∈",
    ("plusminus", 658, "5ecd6655055e0e5c0a459695"): "±",
    ("uni27E8", 432, "7761bb2aaea4516e0a23037a"): "⟨",
    ("uni27E9", 432, "642c0fdbccf4eba50fcc15df"): "⟩",
    ("equal", 563, "ee696e408175a8ffc9f60880"): "=",
    ("parenleft", 458, "199464aa11e23480727664ca"): "(",
    ("parenright", 458, "e19356b3e5760f6a1baf78d7"): ")",
    ("slash.left", 430, "0598eca4a5f709f26b68af63"): "/",
    ("uni27E8", 401, "a0bcc38309d6a16b0d999710"): "⟨",
    ("uni27E9", 401, "fdabedd8248324e21363a410"): "⟩",
    ("mu", 686, "9061cec1014e760f3261adb1"): "μ",
    ("pi", 600, "4db3f1c62b2fadce7e7cfde7"): "π",
    ("phi", 577, "541c92a2393c331cc2821883"): "ϕ",
    ("beta", 564, "6fc07992783d9fb2f04308c3"): "β",
    ("less", 780, "3d644f6f0e294fbb8a411b40"): "<",
    ("alpha", 571, "cc25e6b3d8e104d2e9927a09"): "α",
    ("comma", 331, "205742f69b3c241b3cc2cee8"): ",",
    ("gamma", 502, "8c978e1e9f9bc6e4e58dbcd8"): "γ",
    ("omega", 655, "e51804b8526a02c3773008a4"): "ω",
    ("sigma", 534, "6905b85acb3d3ea40c4d750d"): "σ",
    ("slash", 470, "b7886f54067cc4f40a783e4a"): "/",
    ("Delta1", 804, "f427d01b22f84c4b7e46a4d1"): "Δ",
    ("Omega1", 778, "717b4d55707820616c37d6eb"): "Ω",
    ("period", 275, "79ce688254ade64bd0efcb89"): ".",
    ("greater", 780, "878f61e25ddcefcea33026fe"): ">",
    ("parenleft", 373, "0e830dd08b3378932eb84770"): "(",
    ("parenright", 373, "631ca9d3946c40fad1d5312f"): ")",
    ("less", 780, "1199305baef537bbde3cb071"): "<",
    ("comma", 331, "c5bfa4b6f0177fcc1ee50f2f"): ",",
    ("Gamma1", 642, "0d06d72cd14c2fc0ff04caaf"): "Γ",
    ("Sigma1", 762, "745dd41e969ab4099f9bbd73"): "Σ",
    ("lscript", 468, "3178973bd17fea3b89d60a40"): "ℓ",
    ("bigtriangledown", 954, "e35309793d0996ca7b9abb18"): "▽",
    ("bigtriangleup", 954, "5d0f9ce0572f23273c68f63c"): "△",
    ("mu", 602, "1186157d93e5ed6dea1112bb"): "μ",
    ("chi", 625, "0e156fe888b8a33b20cfb42b"): "χ",
    ("eta", 496, "518aca8f792294817cefdee1"): "η",
    ("phi", 595, "18c6b094940398304efe05ca"): "ϕ",
    ("psi", 651, "7d27ca0dcd6a599443b31536"): "ψ",
    ("rho", 517, "376ca4f6be051aadc735b774"): "ρ",
    ("beta", 565, "619ba3d6be2e682e7163ac22"): "β",
    ("less", 777, "02e1a814186a5210d41bbbbf"): "<",
    ("zeta", 437, "d9e716fda72593133596cf74"): "ζ",
    ("delta", 444, "0b18b0e716a200cf35ea9c14"): "δ",
    ("gamma", 517, "afeceb0b43c7705056131b1e"): "γ",
    ("sigma", 571, "6a8a197113ba2f9415b561c5"): "σ",
    ("lambda", 583, "23b5a760fdd6b20e43adc9a1"): "λ",
    ("vector", 500, "f8060a26496d006cb9e1f246"): "⃗",
    ("greater", 777, "08c2b1049ab8cca8a4a45496"): ">",
    ("beta", 698, "3eb974de98ac2c7b8d9f73fa"): "β",
    ("comma", 379, "bdeeb923e95f8c87413a1597"): ",",
    ("gamma", 652, "d44aee8466f8cd3d487f64c3"): "γ",
    ("chi", 713, "3a78e4d88cf6ecbe3fa86c62"): "χ",
    ("phi", 686, "7183545922433f5c6425e677"): "ϕ",
    ("beta", 647, "cee4e3263c23ac20a70e900a"): "β",
    ("zeta", 519, "de51d6af55a7b8f18dd9d884"): "ζ",
    ("comma", 339, "053cbc6a375ecbdcd00d28fa"): ",",
    ("gamma", 600, "5adcdaeabf2a91a4251d09eb"): "γ",
    ("sigma", 662, "e328e9391b9f5a8c254d27fd"): "σ",
    ("mu", 619, "7d811f232b8f3a179d958121"): "μ",
    ("pi", 588, "9b5b1ba291307c307fc17d89"): "π",
    ("chi", 640, "0967d7f328327700a371ad31"): "χ",
    ("eta", 513, "038a98417b6d7bc84dfd6e7f"): "η",
    ("phi", 611, "5efd94340c28b8cb61e67b2a"): "ϕ",
    ("rho", 529, "df2dd8032f8d0c78d168a77f"): "ρ",
    ("tau", 452, "54206c047cfbfc16f137d254"): "τ",
    ("beta", 579, "00d1de000cd9a48deec3672c"): "β",
    ("less", 799, "f3f67ed923038700dcf7cfb9"): "<",
    ("alpha", 658, "6d3d4bd22734041cfea046be"): "α",
    ("comma", 285, "14edf38c9be1317e1889d3f8"): ",",
    ("gamma", 530, "a847ca78ebcb35f170dfacf4"): "γ",
    ("omega", 639, "6035e9f032cb6da6be4e724f"): "ω",
    ("sigma", 587, "a7dcd1f6457fc03228d2ed6b"): "σ",
    ("slash", 513, "b89d32115d72a1191888be85"): "/",
    ("period", 285, "8a058033c91ca217b187b0ad"): ".",
    ("greater", 799, "a5a1393ad6685be6b8a1dfc2"): ">",
    ("bardbl", 500, "4f5241b6c6f174a7de69c7a3"): "‖",
    ("infinity", 1000, "4cd3efbe42be8384312c3aa7"): "∞",
    ("infinity", 1222, "720eb920f94acdaf16c6b696"): "∞",
    ("bar", 339, "4dd143fe365ceb9ccd77e5bf"): "|",
    ("angbracketright", 462, "f7290a0fb212a402b1d4302c"): "⟩",
    ("infinity", 1138, "55fa4a8c5ebacdfec9b47afa"): "∞",
    ("multiply", 892, "9d02ab6f11d304f443d49178"): "×",
    ("radical", 938, "1f7d85b3f376f2b34c68bc4a"): "√",
    ("proportional", 799, "8d95f591f058c203b2d93374"): "∝",
    ("less", 547, "2cb1984c67308f3bf64d0edb"): "<",
    ("plus", 603, "f54d2a39b7f1a1e1b2a286cf"): "+",
    ("minus", 603, "f3edc3c20c81d75a6fcea7b2"): "−",
    ("approxequal", 547, "d4d7d749f9485850ad9264f1"): "≈",
    ("element", 433, "f4179704a01e5d582d46336b"): "∈",
    ("greater", 547, "32da1950528b149aee38fdd4"): ">",
    ("multiply", 603, "bc40d04d8402a5092f2b48cd"): "×",
    ("plusminus", 603, "1460fc7b877cf2fa1f98a5bf"): "±",
    ("proportional", 831, "cb318d7d9c6ffe96d7416a12"): "∝",
    ("uni27E8", 390, "b31227108c90df4d9d0f625c"): "⟨",
    ("uni27E9", 390, "f4812df22bc4b11cec783e46"): "⟩",
    ("infinity", 974, "c36e780a59cb78428a9f2fc4"): "∞",
    ("multiply", 619, "406ffa65453e8be59c865ff6"): "×",
    # Additional certified extension pieces from Type 1C math faces.
    ("braceleftbigg", 618, "87da04d40de53ae48e037965"): "{",
    ("bracerightbigg", 618, "e583006704e89a86c7c4e1e7"): "}",
    ("bracketleftbigg", 545, "19f9b62d177c80d93c8a50cb"): "[",
    ("bracketrightbigg", 545, "3f7f97216f76e98a60f988a0"): "]",
    ("parenleftBig", 545, "dc9f2e33cc196717785725b4"): "(",
    ("parenrightBig", 545, "95c8cc237aae44e585c32a71"): ")",
    ("radicalBig", 829, "fbc7ac8f569f0892fd64cc99"): "√",
    ("summationdisplay", 1415, "cedad83436760f4af8c93c2d"): "∑",
    ("vextendsingle", 325, "866475b615deaa7dde39ea4b"): "⏐",
    ("circumflexnosp2char", 556, "62b2e393a3b4613e89faa062"): "ˆ",
    ("horizcurlybracketext", 488, "4be5dc284ddb57521f555933"): "⎯",
    ("upcurlybracketleft", 376, "273350023ac9c2cf8ccf3121"): "⏞",
    ("upcurlybracketmid", 736, "613ca390b617d6cc33f037cd"): "⏞",
    ("upcurlybracketright", 376, "e70519b73e9b59945e3574ee"): "⏞",
    ("g70", 549, "235b96acbe2bde1e31c6ae3b"): "χ",
    ("bracketleftbt", 384, "bddebdc402792609c16a8d47"): "⎣",
    ("bracketleftex", 384, "a9f3f9847b00e97cfd8fc121"): "⎢",
    ("bracketlefttp", 384, "73a0cbaf647defee69579e30"): "⎡",
    ("bracketrightbt", 384, "5916bd72d40787696461fa0d"): "⎦",
    ("bracketrightex", 384, "2543875b923cc0407b3072e5"): "⎥",
    ("bracketrighttp", 384, "6f537baa624724f43e56a36f"): "⎤",
    ("parenleftbt", 384, "b6af70b791ee31811ae37ce4"): "⎝",
    ("parenleftex", 384, "d6e5d357ec6bcfcd731f838b"): "⎜",
    ("parenlefttp", 384, "01175d2f4eaafbb70cfbdcab"): "⎛",
    ("parenrightbt", 384, "f864aae26532d4ca7fb49328"): "⎠",
    ("parenrightex", 384, "20471af6aa9aa5fb7526d1fe"): "⎟",
    ("parenrighttp", 384, "749b8424e3dc3cd8267b0d86"): "⎞",
    # Legacy publisher symbols and scalable delimiters.
    ("f", 375, "573e2066172afe352d298220"): "{",
    ("g", 375, "eb7778390555fef587bf139a"): "}",
    ("k", 500, "dfdbddb718a5366d7be323b0"): "‖",
    ("p", 843, "9f051544f94df6fbc1194454"): "√",
    ("C1", 281, "0d65ad7e605e163bfb423d26"): "·",
    ("C3", 520, "5ca5da073271ed75817c0cd3"): "∗",
    ("C10", 802, "b5232c7b052d4323b560c2b0"): "⊗",
    ("one", 1020, "ff2444aa343cdb65cb13cdb9"): "∞",
    ("two", 625, "e5f19c010dfdf69bc19170fc"): "∈",
    ("eight", 552, "306262dd05ea6daa9eb38ff6"): "∀",
    ("D", 604, "3bf5ac559e2b05ad94089ca9"): "⟨",
    ("E", 604, "a323f3f7e85c783da70e2c3b"): "⟩",
    ("f", 1000, "2a0a0354ecd934d8c7b8899c"): "˜",
    ("r", 1000, "b8a7e4222e7062d40674a7f7"): "√",
    ("z", 447, "5bd617407675eb1eec9b23db"): "⎛",
    ("C10", 468, "8fa37d4293092a7c95ebdd39"): "⟨",
    ("C28", 750, "e105ebbc433c91295fba1063"): "⟨",
    ("C29", 750, "fd29e603d8fb12ea31cd5437"): "⟩",
    ("bar", 447, "8203b0fddaa2d25567ed26b2"): "⎝",
    ("ffl", 208, "3e481fc902603247cbb3472d"): "‾",
    ("two", 656, "716ac4a69ad4feb6c646b012"): "⎡",
    ("five", 656, "d8f3afae543efcbd8360e6f5"): "⎦",
    ("four", 656, "ff66a1ddf6165f32390f54d5"): "⎣",
    ("less", 885, "1bb91d943414f907cabc23f4"): "⎨",
    ("nine", 885, "62b5bd616f499e77bd6e9a1c"): "⎞",
    ("plus", 802, "07d0e2f1cd6750408eb8f8f2"): "⟩",
    ("colon", 885, "160bbf0a8e81e93c05ef3519"): "⎝",
    ("eight", 885, "984b66b8570d0f4581f79bf3"): "⎛",
    ("equal", 885, "ef78bb22c527d00f051c47c8"): "⎬",
    ("three", 656, "854aff4a23f56e21e27e6bac"): "⎤",
    ("asterisk", 802, "e39729f6c6afd3dc3c3c96d4"): "⟨",
    ("braceleft", 447, "df0373b2cdb4e04f17098d26"): "⎞",
    ("braceright", 447, "47766327f43049dedc4e9e0e"): "⎠",
    ("numbersign", 572, "bb1f742817da0b65f4037282"): "]",
    ("parenleft", 802, "e2aa0c6cee3724272233da65"): "{",
    ("quotedbl", 572, "2bffe4057030cd958133592b"): "[",
    ("semicolon", 885, "b687a6e61d6f9d996934e47a"): "⎠",
    ("C15", 395, "e9a936853769bda26081c81b"): "ϵ",
    ("less", 770, "58f16a6e2f0fe9d4d6c0811a"): "<",
    ("greater", 770, "f552285ff6bdd3d4e95ba188"): ">",
    ("C18", 500, "ab3728a12b57a200a098c1ef"): "ˋ",
    ("C19", 500, "bf95735f73ce70ea806e2705"): "´",
    ("C20", 500, "feb720820e9681a5e23e999a"): "ˇ",
    ("Euro", 500, "d7d93a80102428fa2f80324b"): "¨",
    ("r", 822, "e86c641fd3af8d9d460e5661"): "∇",
    ("y", 437, "3da27f56a5bffce1ff7cc079"): "†",
    ("C17", 770, "2cd5014685d84af99a810700"): "≡",
    ("C21", 770, "f553a70e4751b6987fbde792"): "≥",
    ("C29", 1000, "dda4b002cc399209254fcb00"): "≫",
    ("one", 1000, "bda1a7536b47cc5cbd10decd"): "∞",
    ("two", 656, "ab6982d7f729ba915a6a3e0d"): "∈",
    ("exclam", 1000, "61cf6587d3b1ed8ca21da274"): "→",
    ("numbersign", 500, "2457ec46c514f93cdbf2a42a"): "↓",
    ("parenright", 1000, "a45459158e69cb82ec0ec541"): "⇒",
    ("quotedbl", 500, "fff446543058b535e2fffdf6"): "↑",
    # Computer Modern subsets without a vendor notice.
    ("angbracketleftBig", 611.109375, "3bf5ac559e2b05ad94089ca9"): "⟨",
    ("angbracketleftbigg", 750, "e105ebbc433c91295fba1063"): "⟨",
    ("angbracketrightBig", 611.109375, "a323f3f7e85c783da70e2c3b"): "⟩",
    ("angbracketrightbigg", 750, "fd29e603d8fb12ea31cd5437"): "⟩",
    ("bracketleftBig", 472.21875, "843dd5758da2fa70541d4db9"): "[",
    ("bracketleftBigg", 583.33203125, "2bffe4057030cd958133592b"): "[",
    ("bracketleftbigg", 527.77734375, "aae16b48d079c10e24cc4cc5"): "[",
    ("bracketrightBig", 472.21875, "9910c074afc48a1a2248969e"): "]",
    ("bracketrightBigg", 583.33203125, "bb1f742817da0b65f4037282"): "]",
    ("bracketrightbigg", 527.77734375, "b5550325d0ec61d1fdce39c3"): "]",
    ("integraldisplay", 555.5546875, "4c3bebf995b9499bdb40790e"): "∫",
    ("parenleftBig", 597, "99122aeff094933161c2d21d"): "(",
    ("parenleftbig", 458, "29948dbf21f6205e93364a4f"): "(",
    ("parenleftbigg", 736, "e0f83c72ab72c910a5ee28bd"): "(",
    ("parenleftbigg", 736.109375, "e0f83c72ab72c910a5ee28bd"): "(",
    ("parenrightBig", 597, "334a03327ffa7156b578ece2"): ")",
    ("parenrightbig", 458, "e097f9b2d6adb76d9a400120"): ")",
    ("parenrightbigg", 736, "94d4a8658f00381681cf02a8"): ")",
    ("parenrightbigg", 736.109375, "94d4a8658f00381681cf02a8"): ")",
    ("parenrightbt", 875, "774be50905c0aec1968973be"): "⎠",
    ("parenrighttp", 875, "d4ae4cdc951b0d25b8189f9a"): "⎞",
    ("radicalBig", 1000, "abb6905df2a5bfce87f7a581"): "√",
    ("radicalBigg", 1000, "d4bbf566c67032ea3f40de8a"): "√",
    ("radicalbig", 1000, "c15a9d5e411d19183ae2b039"): "√",
    ("radicalbigg", 1000, "b8a7e4222e7062d40674a7f7"): "√",
    ("summationdisplay", 1444, "3b0b84feb33ccf2ad11f0b10"): "∑",
    ("summationdisplay", 1444.44140625, "3b0b84feb33ccf2ad11f0b10"): "∑",
    ("summationtext", 1055, "5c1f9b41a897375d3c1decbb"): "∑",
    ("summationtext", 1055.55859375, "2cab3b7de1e6fb1038336d80"): "∑",
    ("vextendsingle", 333.33203125, "17daffc9ae7c64ee03c28aed"): "⏐",
    ("tildewide", 646, "163eff6a4dd67db62c2c2063"): "˜",
    ("integraldisplay", 570, "40d995c613f1cdb7fac78e54"): "∫",
    ("parenleftbigg", 756, "dd1e58ee6049e7d2b0f0f3b4"): "(",
    ("parenleftbt", 899, "7f8d16e571eae61db365e079"): "⎝",
    ("parenlefttp", 899, "0f6ad29040fb81180866b329"): "⎛",
    ("parenrightbigg", 756, "e7145a4dbe53f979f37aa964"): ")",
    ("parenrightbt", 899, "128e2f265576b12590909f42"): "⎠",
    ("parenrighttp", 899, "1ea4c68b2d75d0a4dff270b3"): "⎞",
    ("radicalBigg", 1027, "76cbe4592e69059097bf8253"): "√",
    ("radicalbig", 1027, "6b00c8165fd94ea40ea8e986"): "√",
    ("summationdisplay", 1484, "58d30e6e709d281a8877c760"): "∑",
    ("bar", 277, "92687c405ab5b3fc7e6c10c2"): "|",
    ("minus", 777, "9e67348208da07e2414675e7"): "−",
    ("angbracketleft", 388, "a9167499c25bd5c016f5c2ad"): "⟨",
    ("angbracketright", 388, "849c20a42002074da4c07492"): "⟩",
    ("approxequal", 777, "192ffa60e7430af2ffb75e4f"): "≈",
    ("braceleft", 500, "8ecf832d57fa8f3fcc5fc8a1"): "{",
    ("braceright", 500, "89e149dfac0024aaf5e14e2b"): "}",
    ("element", 666, "3f8957aa646cbce5aa683dc7"): "∈",
    ("greatermuch", 1000, "c37a26779feba76a2301a389"): "≫",
    ("lessmuch", 1000, "02a50e6657dbfb36c0c59c12"): "≪",
    ("multiply", 777, "77f251d873f440109b6f9bf1"): "×",
    ("plusminus", 777, "7db7265492683fb49a7ba401"): "±",
    ("propersubset", 777, "b52223c796d3f397b17df9c9"): "⊂",
    ("radical", 833, "12b2e3018cee166ebd3c44ec"): "√",
    ("similar", 777, "5492208b0221a9659a92c8a9"): "∼",
    ("minus", 892, "32876dbb7c555479fd539830"): "−",
    ("prime", 329, "ff9ad16dcf1e030477751afc"): "′",
    ("dagger", 523, "52172636aab368694ffed3f0"): "†",
    ("asteriskmath", 585, "ea4dc2b0a58f248407de1147"): "∗",
    ("negationslash", 0, "997d9578c6974d2467b85522"): "∕",
    ("bar", 285, "8bb68fae00129fbf09e83b3e"): "|",
    ("minus", 799, "b19f50310a558ea3c95ba030"): "−",
    ("angbracketleft", 399, "5993735b64c2af221ee7db17"): "⟨",
    ("angbracketright", 399, "9a8aad3e5beb0b36ef5354b1"): "⟩",
    ("approxequal", 799, "8b253b9f66e474118295d30f"): "≈",
    ("arrowleft", 1027, "dc2002350632be6f281e3ced"): "←",
    ("arrowright", 1027, "c6bd3aa7c2837a05b7895240"): "→",
    ("braceleft", 513, "1185216d9e15c127217aa7ae"): "{",
    ("braceright", 513, "20f3a58d888ed141f32bb678"): "}",
    ("element", 685, "4a017a0d4623f0f27569f8d0"): "∈",
    ("similar", 799, "a2bc9374160231ae4d4ec861"): "∼",
    # Mathematical Pi Type 1C subsets. The external character codes differ
    # between papers, so recognize each observed outline, width, and glyph name.
    ("H6023", 389, "4dd177b9a9a506589d100ddf"): "→",
    ("H6124", 333, "f350779c8a8e70f7c0827ff1"): "→",
    ("H33527", 833, "b65a679980f3eb083eb086ce"): "=",
    ("H33528", 833, "4c2f4f0802cf95f57835687c"): "∈",
    ("H9254", 556, "da04ffe79c6c524e01ff5c44"): "δ",
    ("H6036", 556, "b1b1fbce2823ef3c2a016c43"): "ℏ",
    ("H9003", 611, "1705cefe155586ea426a24e0"): "Γ",
    ("H9004", 667, "5a5f2d1ed7832139f19266cf"): "Δ",
    ("H9018", 667, "5dec54551185e13d82c088d0"): "Σ",
    ("H9021", 778, "7c961d4962962e8db3ee4b99"): "Φ",
    ("H9024", 778, "bc64da9b33b85479befb5ac9"): "Ω",
    ("H9251", 611, "894c0ca866d3ef93d21b04d4"): "α",
    ("H9252", 611, "abf04fc10b639f1fd9937faa"): "β",
    ("H9253", 556, "1abcff968718bd8826e7fae7"): "γ",
    ("H9254", 500, "e8da8712014ecce28e70a4ec"): "δ",
    ("H9255", 500, "01969beea4147dff3393213e"): "ε",
    ("H9256", 444, "f3e1883479251a6ec1b97d72"): "ζ",
    ("H9257", 611, "0e7ec0a358cf520c563a98ad"): "η",
    ("H9258", 500, "df3f2944cb43d7aed57908c8"): "θ",
    ("H9260", 556, "c6791de6467532cf09a8c9e8"): "κ",
    ("H9261", 556, "4bf8f7bf7e2abfb1fdc17127"): "λ",
    ("H9262", 667, "61230f7a9a951f209dd9ee47"): "μ",
    ("H9263", 500, "4987fe7b1648d3994d229fd0"): "ν",
    ("H9264", 444, "10cab72cdd19611d4f9b15af"): "ξ",
    ("H9266", 667, "63b75d8890d01ba40e6bb611"): "π",
    ("H9268", 611, "2a86044d688ad6b181aa1d23"): "σ",
    ("H9270", 444, "5ee3d37505d6a87cc49375e5"): "τ",
    ("H9272", 611, "d389dd04a94780adb57c762e"): "φ",
    ("H9273", 556, "bdfde063895dfb5d4db8b5ac"): "χ",
    ("H9275", 667, "93a44e52d7b65ad96d641740"): "ω",
    ("H9278", 667, "9c0c119e8c6e6a0ecfd4e133"): "ϕ",
    ("H9280", 444, "5affa3a711cbb20f07b900ca"): "ϵ",
    ("H11002", 833, "6b67794f0ba03b001196af61"): "−",
    ("H11003", 833, "defcc5a8e21f4b83452a43fa"): "×",
    ("H11006", 833, "7198be47446458f22d3fac44"): "±",
    ("H11008", 667, "058e0698425287347fe233c7"): "∝",
    ("H11009", 667, "f678778eabb8835a0b66b732"): "∞",
    ("H11021", 833, "44fe8fce68a8c77ba37e463e"): "<",
    ("H11022", 833, "00d0b447b2364a2c9768a770"): ">",
    ("H11270", 833, "22446950dc97a295cbb90846"): "≪",
    ("H11271", 833, "83a7130c9599b32ebb9e5d98"): "≫",
    ("H11351", 833, "25ed8f4a636e23b31b4cc2f1"): "≲",
    ("H11407", 833, "c64531994a9d83a58e7ca646"): "≳",
    ("H11408", 278, "c41e46f68f3b6034c9f59589"): "/",
    ("H33355", 833, "8fdef0f380f986b73d927d17"): "≤",
    ("H33356", 833, "c81f18821729c2c7e464aff5"): "≥",
    ("H11036", 833, "6c4a0e56178eca07715ffcf5"): "⊥",
    ("H11011", 833, "7ddaf84ee044576cde965326"): "∼",
    ("H11013", 833, "befd7af2187bea0f85123a1e"): "≡",
    ("H11015", 833, "fed875d05894f49f2bead0a6"): "≈",
    ("H11229", 833, "6af73976d1db90936a12ba60"): "≃",
    ("H20841", 222, "0a02b1cdc06b37d70e7ad29c"): "|",
    ("H20848", 500, "07534138d6bac18bf9d5b132"): "∫",
    ("H20849", 333, "4c8aed75ed0d2367d8e84441"): "(",
    ("H20850", 333, "92c3e493ae79f106b8bb5f65"): ")",
    ("H20851", 333, "8168687989b1a41fa74cd972"): "[",
    ("H20852", 333, "56273d328977ad647b1d69ed"): "]",
    ("H20853", 333, "43cdd4b6d6ab5c4b7674c35a"): "{",
    ("H20854", 333, "94e75c696804049217fc9f61"): "}",
    ("H20855", 333, "8b0fd1674ebc381587526512"): "⟨",
    ("H20856", 333, "55b730de9c01d0f98ef7fd30"): "⟩",
    ("H20858", 667, "f44c0c4235ebd3d746c14142"): "∑",
    ("H20862", 500, "0accc95bde7a4eeb06fa2916"): "/",
    ("H20863", 667, "b6e1b83ad2211315609c8573"): "∏",
    ("H20870", 222, "5a2a3725f65f6db02753f487"): "|",
    ("H20873", 222, "cf30d2e355d42b0d893d818e"): "(",
    ("H20874", 222, "887acb33b8ce49136afaa729"): ")",
    ("H20875", 222, "4acd1405d6dcadf26b965177"): "[",
    ("H20876", 222, "9e8647ab4e28bd2b20e3c1bb"): "]",
    ("H20877", 222, "53c11537d057922adf695177"): "{",
    ("H20878", 222, "bc8566a30c86660a58aca2ce"): "}",
    ("H20879", 167, "5989b5c89319e6ea0def7251"): "|",
    ("H20881", 444, "931545a81b9011d78da75bbb"): "√",
    ("H20883", 222, "c146a33b2908a111a7b1cc07"): "⟨",
    ("H20884", 222, "6a97e942cca1e2602b20a149"): "⟩",
    ("H20885", 278, "9748e4b7fb8ead3ae1adddab"): "∫",
    ("H33360", 833, "fed875d05894f49f2bead0a6"): "≈",
    ("H5129", 500, "f81969976b61e38bc21612cf"): "ℓ",
    ("d", 500, "594597dae0eee4c95bbd0700"): "δ",
    ("l", 552, "31ea4d5566c76970bb38b322"): "μ",
    ("C138", 270, "d19a32937fbe4fcba50de4f1"): "]",
    ("C25", 781, "cabaed85c203d7a04b3d3360"): "≈",
    ("slash", 760, "7c1c6e6f36bffb4126476d94"): "∝",
    ("zero", 270, "0b9e83125b17c20c4bb8f7c2"): "′",
    ("y", 500, "33aec27e66cb5bdab281bbea"): "†",
    ("onehalf", 270, "2c1689cd790f997194cdeb68"): "[",
    ("C12", 322, "17daffc9ae7c64ee03c28aed"): "|",
    ("C11", 468, "3136956445956b604d73add3"): "⟩",
    ("b", 552, "f93b75937405f2c9b70b7a21"): "ˆ",
    ("e", 552, "ab20fadffdc273b6fdc13587"): "˜",
    ("s", 1000, "d4bbf566c67032ea3f40de8a"): "√",
    ("C2", 406, "06b1dcde4c3c331655f93a61"): "[",
    ("C3", 406, "0b599cb0656647799eb34cea"): "]",
    ("R", 468, "538bbfa7c263660ab2a0a86e"): "∫",
    ("afii9843", 552, "2c51bac69a7efaee3a7fabbf"): "π",
    ("afii9821", 719, "9037e9da5444be5aefc4b03a"): "Ω",
    ("afii9829", 500, "55582c9076496fe39a432d9f"): "δ",
    ("afii9853", 719, "3adcc36f0cb7313e83d40634"): "ω",
    ("afii9838", 500, "ce347f2f01b022148e72adb3"): "λ",
    ("afii9835", 500, "0f6acfd41e0d1deb191cff31"): "θ",
    ("afii9818", 719, "1235f4ecba947419c686aeda"): "Φ",
    ("afii9826", 552, "d830adcba3b6f0b5ae347e96"): "β",
    ("afii9851", 500, "31fdb82b031a54e656027d0b"): "χ",
    ("C22", 500, "f1d06a0196a7f3cc6845f7c8"): "−",
    ("ae", 333, "3853ce91ba59bf4fba8e41ee"): "⟩",
    ("asterisk", 500, "9b6426a347f5538497a346a2"): "∗",
    ("m", 552, "8d26adca1031b22d89704a43"): "μ",
    ("p", 552, "19ebca6e5c6358c55e82c1a4"): "π",
    ("comma", 833, "44fe8fce68a8c77ba37e463e"): "<",
    ("period", 833, "00d0b447b2364a2c9768a770"): ">",
    ("one", 833, "d2144f75940647160fd615fc"): "+",
    ("two", 833, "6b67794f0ba03b001196af61"): "−",
    ("three", 833, "defcc5a8e21f4b83452a43fa"): "×",
    ("five", 833, "b36b7b2a86f594de333809b4"): "=",
    ("six", 833, "7198be47446458f22d3fac44"): "±",
    ("C0", 447, "29948dbf21f6205e93364a4f"): "(",
    ("C14", 572, "ee274af10fd1b20327b38661"): "/",
    ("C3", 500, "fd7f9631919721092169867f"): "∗",
    ("f", 500, "c74dbc71eafe9daf481f6db8"): "{",
    ("g", 500, "8a76842ef1c7460201644e4f"): "}",
    ("asciitilde", 500, "a599c41e5b369dbd16aa798f"): "∼",
    ("C18", 729, "e0f83c72ab72c910a5ee28bd"): "(",
    ("C19", 729, "94d4a8658f00381681cf02a8"): ")",
    ("C8", 572, "d4b48e8893e5a1ba12821d72"): "{",
    ("C9", 572, "b34b9368a5981b6daf308e50"): "}",
    ("Eth", 364, "1d3e87f9408be68da50f6c98"): "∫",
    ("eth", 479, "0f4007cda54c7d65f48dc50f"): "∫",
    ("C28", 1000, "3b7eb8567aa5017481bdfc99"): "≪",
    ("C24", 770, "a5165e2d6e89c5f347ceee7e"): "∼",
    ("C25", 770, "02962204a9ef405ba056391c"): "≈",
    ("C1", 270, "61d3d489d46f758f4200cdcb"): "⋅",
    ("slash", 770, "c156f0663539b44ac7933659"): "∝",
    ("C0", 781, "d1864c5e8ef24d9c9e2b1e42"): "−",
    ("exclam", 1104, "37da3eee7ddd2b6450b6fdf6"): "→",
    ("h", 364, "859531169e3d33fefb013651"): "⟨",
    ("i", 364, "a6bcf1a4a8561c0c8f4edc51"): "⟩",
    ("j", 281, "8b85339d8aedf0bb42509a0e"): "|",
    ("onequarter", 781, "aa69084fae7fccaf3ed7147f"): "=",
    ("Thorn", 333, "5642b6a0351c00c2949cdf98"): ")",
    ("eth", 333, "341e1950918c9715efbd401e"): "(",
    ("thorn", 781, "8e84b8d7f0dfdad3f6a38805"): "+",
    ("equal", 500, "4f9f2633803b58b9618a8632"): "/",
    ("quoteleft", 406, "e5808d8f3b18b83bd7b038b7"): "ℓ",
    ("C2", 770, "f4b6f6df98f1ebe4bc4819c4"): "×",
    ("C14", 500, "d7dd683382f66bc3e6c196fb"): "∘",
    ("p", 1000, "c15a9d5e411d19183ae2b039"): "√",
    ("q", 1000, "abb6905df2a5bfce87f7a581"): "√",
    ("C5", 906, "7a687575b69efec3e652eb46"): "Π",
    ("C26", 427, "43b843b887b701d41ba8c92e"): "⎨",
    ("C27", 427, "7c4b1c81507d89e1f85fd5eb"): "⎬",
    ("C18", 500, "fd153b8ca98935f45761924f"): "(",
    ("C19", 500, "628c6201fb6eca7092e68a94"): ")",
    ("R", 635, "901688b5f6098bcb3d2c9dc3"): "∫",
    ("Z", 645, "835aac1a8d0781965aead8da"): "∫",
    ("C222", 833, "3ebcc494e54293d6b93dde54"): "≠",
    ("C211", 791, "a37d33d0e102cf081ec5ac24"): "©",
    ("C24", 833, "7ddaf84ee044576cde965326"): "∼",
    ("C6", 833, "7198be47446458f22d3fac44"): "±",
    ("C29", 1052, "27a61248d486d6ceb4407cbe"): "≫",
    ("C20", 833, "022a96fee549930aca771182"): "≤",
    ("C3", 500, "94bba223e0842772156d2df1"): "∗",
    ("exclam", 947, "34602ba7974dbf59bcd9c104"): "→",
    ("dollar", 947, "63594a28f1181af00df853c4"): "↔",
    ("two", 833, "61687a5eca7cc7eee3d94a0b"): "∈",
    ("C28", 520, "1379ebd72e7e944d9b92f93f"): "τ",
    ("C0", 614, "1705cefe155586ea426a24e0"): "Γ",
    ("underscore", 104, "af4952472e8ca113dbc384a9"): "˙",
    ("C20", 552, "232643b18ce956edc44d6c04"): "[",
    ("C21", 552, "152ee6518ea745b1e9810a26"): "]",
    ("P", 843, "6285aaae5f47664540a3f8e0"): "∑",
    ("X", 1125, "3c3019d2df56de5f877fd1a2"): "∑",
    ("p", 666, "34c03226924bdb52a43f0175"): "√",
    ("C13", 635, "0965343dcee4b08f624cc4bf"): "γ",
    ("C12", 708, "44778febd7ebdef6d775e076"): "β",
    ("C14", 604, "9a10792117ccf06f5ed26fa0"): "δ",
    ("C21", 604, "4b9888e59c0cbc6a15f5883c"): "λ",
    ("C16", 468, "72511f25794dc57869b73821"): "ζ",
    ("C24", 572, "a35f9b40cc1750110ef40e90"): "ξ",
    ("quotedbl", 552, "cf5bbef184f54d71d190eedb"): "ε",
    ("at", 552, "5f8b0d6a22c097c08ab30275"): "∂",
    ("C7", 833, "b7e713d121910fece77d8e6e"): "∓",
    ("C138", 333, "9c7a84a15a89a2cdc0daea20"): "]",
    ("zero", 291, "75dc4496c02021f986f419a6"): "′",
    ("y", 635, "9f7b4336904fa2f4c60e5716"): "†",
    ("onehalf", 333, "d4c2d2ba5ff71f3bad0fd9a5"): "[",
    ("C8", 822, "46f90e1f5f9c67f6a25cb161"): "Φ",
    ("C6", 739, "6df0b17b1f6bdca8fc8bc472"): "Σ",
    ("C22", 333, "262b57e1b8ff67c27a80799d"): "¯",
    ("C10", 854, "5f6238b7d2cc4421ccc429c2"): "Ω",
    ("asciitilde", 500, "4efd48c64401b219de81d76d"): "~",
    ("C1", 447, "e097f9b2d6adb76d9a400120"): ")",
    ("C223", 822, "4912b168e118a4724ae7b109"): "©",
    ("f", 333, "89e8969429e231e133413219"): "{",
    ("g", 333, "10ec69063315af5888bc9b92"): "}",
    ("g71", 494, "3d35f89a33575c583dd11469"): "δ",
    ("g83", 549, "97d04adddbc34b3bff06ef0c"): "π",
    ("g92", 686, "e6749e42cdecc7ceddcb0c4e"): "ψ",
    ("g178", 329, "e4d9c936974dceea86bba67f"): "⟩",
    ("parenleftbig", 458.33203, "29948dbf21f6205e93364a4f"): "(",
    ("parenrightbig", 458.33203, "e097f9b2d6adb76d9a400120"): ")",
    ("parenleftbigg", 736.10937375, "e0f83c72ab72c910a5ee28bd"): "(",
    ("parenrightbigg", 736.10937375, "94d4a8658f00381681cf02a8"): ")",
    ("parenlefttp", 875, "e856dc23921c92c821d03e4d"): "⎛",
    ("parenrighttp", 875, "0159329a3d96a5e49ddc1e6a"): "⎞",
    ("parenleftbt", 875, "28146f2b54fc26931c17c261"): "⎝",
    ("parenrightbt", 875, "3ecb0f13d33f6b7b9efe618b"): "⎠",
    ("parenleftex", 875, "11d5be101686634983cbed1a"): "⎜",
    ("parenrightex", 875, "814436d9911fc1b9280528d4"): "⎟",
    ("exclam", 770, "c71d6b9b9dd765890d9df12d"): "ω",
    ("colon", 250, "d3cc794b958430dd0a89c05d"): ".",
    ("semicolon", 250, "adec0eeeace0fbbf0cbe75b0"): ",",
    ("equal", 500, "c85917695fce39655777c861"): "/",
    ("C20", 604, "d8dab28acd40db54323dc7b6"): "κ",
    ("C22", 770, "a8663f7e00f3cf358130ea1b"): "μ",
    ("C25", 718, "977cefa9d357844f27e9d274"): "π",
    ("C30", 770, "54dac38000a779f1f093cac9"): "ϕ",
    ("C31", 656, "dfbf5f76c3ccd7b4facd092b"): "χ",
    ("C11", 687, "12811597109f1ad46c2e8a71"): "α",
    ("C18", 552, "f277e7153556489f8bb696a5"): "θ",
    ("C17", 687, "b5094f28a7cacf424251d93b"): "η",
    ("C26", 625, "e20080f77b8294980cfab811"): "ρ",
    ("C27", 708, "3da11d9af9263959505a6de7"): "σ",
    ("C1", 739, "c4d02e2687658c3230bde59c"): "Δ",
    ("h", 333, "ead70e414ea60ae0c37773bf"): "⟨",
    ("i", 333, "df3f4c759a32431f795586b8"): "⟩",
    ("j", 291, "bb70392a06a144bdaa03e625"): "|",
    ("p", 708, "b84e1f8435e8fc8957d7848b"): "√",
    ("Thorn", 333, "1c37fe4cab8a834785aa650c"): ")",
    ("onequarter", 833, "b65a679980f3eb083eb086ce"): "=",
    ("thorn", 833, "d2144f75940647160fd615fc"): "+",
    ("eth", 333, "f9f7ef1cc74b7475b5e14f0a"): "(",
    ("C0", 833, "6b67794f0ba03b001196af61"): "−",
    ("C2", 833, "defcc5a8e21f4b83452a43fa"): "×",
    ("C28", 1052, "d45367ac8261d130ad38bfb6"): "≪",
    ("C25", 833, "fed875d05894f49f2bead0a6"): "≈",
    ("C14", 635, "cd22285d4c7e9f5983c20de2"): "∘",
    ("ffi", 208, "fa25f7a6199e76f48f68ac5e"): "‾",
    ("ffi", 197, "a2fb2c81dc36b2f671e39283"): "‾",
    ("C20", 520, "aae16b48d079c10e24cc4cc5"): "[",
    ("C21", 520, "b5550325d0ec61d1fdce39c3"): "]",
    ("C15", 500, "9afcb5160c4e116717bc1ca3"): "•",
    ("C20", 770, "4392497878e2a9d86a811272"): "≤",
    ("space", 781, "91759e0d662d1a81c138bf8a"): "(",
    ("exclam", 781, "2e4d815087f27b201b31eaf7"): ")",
    ("period", 802, "5adf90a0f3f4f79da43138a6"): "/",
    ("P", 1052, "2cab3b7de1e6fb1038336d80"): "∑",
    ("C16", 593, "99122aeff094933161c2d21d"): "(",
    ("C17", 593, "334a03327ffa7156b578ece2"): ")",
    ("Z", 1000, "9faad3d662df80ea56bc3af6"): "=",
    ("colon", 270, "974e1322ebd2bd75b7752a40"): ".",
    ("underscore", 270, "d150f4247d641f0bc53df302"): "·",
    ("alpha", 571, "5300102a8b76976d86389e45"): "α",
    ("beta", 564, "92b9058a3cb0e8a5a631d26c"): "β",
    ("gamma", 502, "70887b471e10d502c5c48cce"): "γ",
    ("delta", 430, "17661578083a81beb8274e09"): "δ",
    ("eta", 520, "3d11a561c0e3bfae03871f42"): "η",
    ("theta", 440, "37f2d5c62cbbb5cac89d15d9"): "θ",
    ("mu", 686, "9708b65d913c76e5aa07ab41"): "μ",
    ("pi", 600, "23dd13a3ba2b62142662226c"): "π",
    ("rho", 545, "a377942642095a2cd38a2d87"): "ρ",
    ("tau", 433, "22a7d510a0e22ddbe14a90d9"): "τ",
    ("phi", 577, "c84b33b3643f915d0b32cce9"): "φ",
    ("omega", 655, "33569cd43c2a58ddcf8253de"): "ω",
    ("parenleft", 373, "b8ca06c17908f24ae282e680"): "(",
    ("parenright", 373, "bc0eaf280d0ee925576c4e92"): ")",
    ("Delta1", 804, "e0d97f60b4914ec99ca9be8f"): "Δ",
    ("Phi1", 794, "62157577124c8afc9010d952"): "Φ",
    ("period", 275, "372f7a88fd946492f40f575f"): ".",
    ("slash", 470, "eba30f8124c05ff1c8a23513"): "/",
    ("greater", 780, "799151236a8695962bce03b8"): ">",
    ("Omega1", 778, "27df79153ece975cd13ed804"): "Ω",
    ("parenleftbigg", 675, "bf96340134e766dbbba12f68"): "(",
    ("parenrightbigg", 675, "4dac60970c1512f415e7be08"): ")",
    ("summationtext", 1045, "a8952a4abb51dafd8c003b6c"): "∑",
    ("integraltext", 458, "57a9f4441a31d7328b5a88cc"): "∫",
    ("parenleftBig", 545, "784d1fc298b46a51ef0806b2"): "(",
    ("parenrightBig", 545, "4647c85e910e7d77def4faa8"): ")",
    ("sigma", 534, "a15724278b5c5841521b1b13"): "σ",
    ("summationdisplay", 1415, "1bd42fcc3f06b171925fd178"): "∑",
    ("tildewide", 742, "f1191093fd3ed59932fb4cb1"): "˜",
    ("f", 895, "36722b31f7f45b175d4142f4"): "∝",
    ("onehalf", 270, "d8c5b47b61972bc6e054074b"): "[",
    ("onequarter", 770, "600486050d77df0604c0b519"): "=",
    ("thorn", 770, "cf5151b253991e93b55a9eb4"): "+",
    ("C0", 770, "76eb8f6aa998d0d71df8c142"): "−",
    ("C138", 270, "f9f4646fb718abbd87d8056f"): "]",
    ("F", 718, "65b9589e505f832423a8b81c"): "Φ",
    ("b", 552, "afbf19df951e0696433a73fd"): "β",
    ("l", 479, "d885df8b0429ef00c0375447"): "λ",
    ("n", 437, "d88bf951132558e07975b7ba"): "ν",
    ("s", 552, "0041ef0b8ce15f41bfb44248"): "σ",
    ("s", 437, "a65220ca472816832bb8ba65"): "τ",
    ("zero", 270, "229e428675769d950dd38925"): "′",
    ("h", 385, "6af05b2d9d4daff7ed6f3986"): "⟨",
    ("i", 385, "49adfa2516a6e88436a94694"): "⟩",
    ("j", 270, "1e41407fdfea91ea938eb15e"): "|",
    ("Thorn", 385, "f99dfbfb342a8d05e6f72bae"): ")",
    ("eth", 385, "7b6e67374bd7f5b3eff1bc7f"): "(",
    ("C6", 770, "b83aefd3bede6c01921fdeec"): "±",
    ("p", 822, "e1bc4373e8caa824d93fe097"): "√",
    ("dollar", 447, "2df61fb76a429aea03d7047d"): "·",
    ("semicolon", 270, "2c7ef46366bf1c757e388276"): ",",
    ("semicolon", 270, "1dcb30d2cc2bcfe3b386108e"): ",",
    ("equal", 500, "8be01ec04dd7ece2c2de04f4"): "/",
    ("zero", 875, "e856dc23921c92c821d03e4d"): "⎛",
    ("one", 875, "0159329a3d96a5e49ddc1e6a"): "⎞",
    ("at", 875, "28146f2b54fc26931c17c261"): "⎝",
    ("A", 875, "3ecb0f13d33f6b7b9efe618b"): "⎠",
    ("B", 875, "11d5be101686634983cbed1a"): "⎜",
    ("C", 875, "814436d9911fc1b9280528d4"): "⎟",
    ("X", 1437, "3b0b84feb33ccf2ad11f0b10"): "∑",
    ("Z", 552, "4c3bebf995b9499bdb40790e"): "∫",
}


def _verified_outlines(program, outlines):
    """Return only visually verified, exactly matching CFF outlines."""
    if not program or len(program) > 2_000_000:
        return {}
    cff = CFFFontSet()
    cff.decompile(BytesIO(program), None)
    if len(cff.fontNames) != 1:
        return {}
    face = cff[cff.fontNames[0]]
    if "charset" not in face.rawDict and "ROS" not in face.rawDict:
        # ISOAdobe is CFF1's implicit charset. Some compact Type 1 subsets
        # omit the field completely. Only the local inspection copy changes.
        face.rawDict["charset"] = 0
    if tuple(face.FontMatrix) != (0.001, 0, 0, 0.001, 0, 0):
        return {}
    result = {}
    for glyph_name in {key[0] for key in outlines}:
        if glyph_name not in face.CharStrings:
            continue
        glyph = face.CharStrings[glyph_name]
        pen = RecordingPen()
        glyph.draw(pen)
        outline = json.dumps(pen.value, separators=(",", ":")).encode()
        identity = hashlib.sha256(outline).hexdigest()[:24]
        symbol = outlines.get((glyph_name, glyph.width, identity))
        if symbol:
            result[glyph_name] = symbol
    return result


def _verified_publisher_letters(program):
    return {
        1 if name == "C22" else ord(name): ord(value)
        for name, value in _verified_outlines(program, _VERIFIED_OUTLINES).items()
    }


def _verified_math_codes(encoding, differences, glyphs, original):
    """Certify every code of an explicit differences map before replacing it."""
    if encoding == ("name", "/WinAnsiEncoding") and original is None:
        changes = {}
        for name, value in glyphs.items():
            try:
                raw = name2unicode(name)
            except KeyError:
                continue
            if len(raw) == 1 and (0x20 <= ord(raw) < 0x7F or 0xA1 <= ord(raw) <= 0xFF):
                changes[ord(raw)] = ord(value)
        return changes
    if (
        len(differences) > 1024
        or (original is not None and not 0 < len(original) <= 4096)
        or not re.fullmatch(
            r"\[\s*\d{1,3}(?:\s*/[A-Za-z0-9]+|\s+\d{1,3})+\s*\]", differences
        )
    ):
        return {}
    changes = {}
    names = {}
    unchanged = {}
    code = 0
    for token in re.findall(r"/[A-Za-z0-9]+|\d{1,3}", differences):
        if token.isdecimal():
            code = int(token)
        elif code > 255 or code in changes or code in unchanged:
            return {}
        elif token[1:] not in glyphs:
            # Keep a neighbouring literal only if both the Adobe glyph
            # name and the existing Unicode map agree with its ASCII code.
            try:
                char = name2unicode(token[1:])
            except KeyError:
                return {}
            if not original or not 32 <= code <= 126 or char != chr(code):
                return {}
            unchanged[code] = char
            code += 1
        else:
            changes[code] = ord(glyphs[token[1:]])
            names[code] = token[1:]
            code += 1
    if original is None:
        # A simple math subset need not have an original CMap, but all
        # names in the explicit differences map were verified above.
        return changes
    current = FileUnicodeMap()
    CMapParser(current, BytesIO(original)).run()
    if not changes or any(current.cid2unichr.get(k) != v for k, v in unchanged.items()):
        return {}
    changes.update({k: ord(v) for k, v in unchanged.items()})
    # A subset can put a space immediately after the last named glyph
    # without listing it in Differences. Keep its original mapping only.
    last = max(changes)
    if last < 255 and current.cid2unichr.get(last + 1) == " ":
        changes[last + 1] = ord(" ")
    if not current.cid2unichr or any(
        key not in changes
        or (
            value not in {chr(key), chr(changes[key]), "\ufffd"}
            and not (names[key] == "ffi" and value == "ﬃ" and changes[key] == ord("‾"))
            # Some TeX encoders use two Latin letters for the ket
            # brackets. Both outline and name were certified above.
            and (names[key], value, chr(changes[key]))
            not in {("angbracketleft", "ï", "⟨"), ("angbracketright", "ð", "⟩")}
            and not (
                re.fullmatch(r"paren(?:left|right)(?:tp|bt|ex)", names[key])
                and 0xF8EB <= ord(value[0]) <= 0xF8F8
                and value == name2unicode(names[key])
            )
        )
        for key, value in current.cid2unichr.items()
    ):
        return {}
    return changes


def _restore_outline_aliases(face, differences, glyphs, original):
    """Fix known presentation codes only at independently verified outlines."""
    if (
        not original
        or len(original) > 8192
        or not glyphs
        or b"usecmap" in original
        or not re.fullmatch(
            r"\[\s*\d{1,3}(?:\s*/[A-Za-z0-9.]+|\s+\d{1,3})+\s*\]", differences
        )
        or len(differences) > 1024
        or not re.search(
            rb"begincodespacerange\s*<[\da-fA-F]{2}>\s*<[\da-fA-F]{2}>\s*endcodespacerange",
            original,
        )
    ):
        return {}
    catalog = {
        "angbracketright": "ð",
        "angbracketleft": "ï",
        "uni27E9": "ð",
        "uni27E8": "ï",
        "propersubset": "¢",
        "lessmuch": "j",
        "greatermuch": "k",
        "lambda": "¼",
        "alpha": "³",
        "beta": "´",
        "gamma": "µ",
        "delta": "¶",
        "zeta": "·",
        "pi": "Ã",
        "sigma": "Ã",
        "tau": "Ä",
        "chi": "Ç",
        "omega": "É",
        "ffl": "ﬄ",
        "ffi": "ﬃ",
        "Euro": "€",
        "asciitilde": "~",
    }
    if not re.fullmatch(
        r"CM(?:SY|MI)\d+|MnSymbol\d+|AdvP4C4E(?:46|59)|RBLMI|MTSYN|MTMI", face
    ):
        return {}
    mapping = FileUnicodeMap()
    CMapParser(mapping, BytesIO(original)).run()
    values = mapping.cid2unichr
    if not values or any(
        not 0 <= c <= 255 or not 1 <= len(v) <= 4 for c, v in values.items()
    ):
        return {}
    changed = {}
    seen = set()
    for token in re.findall(r"/[A-Za-z0-9.]+|\d+", differences):
        if token.isdecimal():
            code = int(token)
            continue
        if code > 255 or code in seen:
            return {}
        seen.add(code)
        name = token[1:]
        value = glyphs.get(name)
        prior = values.get(code)
        if (
            value
            and value != prior
            and (
                prior in (None, "\ufffd")
                or prior == catalog.get(name)
                or (face.startswith("AdvP4C4E") and prior == chr(code))
            )
        ):
            changed[code] = value
        code += 1
    return (
        values | changed
        if changed and len(values.keys() | changed.keys()) <= 100
        else {}
    )


def _install_symbol_map(document, xref, changes):
    # A single legacy glyph can encode "fi", "ffi" or an equality
    # comparison. CMap bfchar destinations are UTF-16BE strings.
    def encoded(value):
        text = chr(value) if isinstance(value, int) else value
        return text.encode("utf-16-be").hex().upper()

    entries = [f"<{k:02X}> <{encoded(v)}>" for k, v in sorted(changes.items())]
    blocks = []
    for offset in range(0, len(entries), 100):
        chunk = entries[offset : offset + 100]
        blocks.extend([f"{len(chunk)} beginbfchar", *chunk, "endbfchar"])
    mapping = "\n".join(blocks)
    cmap = document.get_new_xref()
    document.update_object(cmap, "<<>>")
    document.update_stream(
        cmap,
        (
            "/CIDInit /ProcSet findresource begin\n12 dict begin begincmap\n"
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
            "/CMapName /PublisherSymbols-UCS def /CMapType 2 def\n"
            "1 begincodespacerange <00> <FF> endcodespacerange\n"
            f"{mapping}\n"
            "endcmap CMapName currentdict /CMap defineresource pop end end\n"
        ).encode("ascii"),
    )
    document.xref_set_key(xref, "ToUnicode", f"{cmap} 0 R")


def restore_publisher_symbols(document, pages):
    """Fix extraction in the translated copy without changing source artwork."""
    seen = set()
    for number in pages:
        for xref, ext, kind, name, *_ in document[number].get_fonts():
            if not xref or xref in seen or (ext, kind) != ("cff", "Type1"):
                continue
            seen.add(xref)
            if not re.fullmatch(r"(?:[A-Z]{6}\+)?AdvPS?[0-9A-Fa-f]{4,8}", name):
                continue
            if document.xref_get_key(xref, "ToUnicode")[0] != "null":
                continue
            ansi = document.xref_get_key(xref, "Encoding") == (
                "name",
                "/WinAnsiEncoding",
            )
            overline = re.fullmatch(
                r"\[\s*1\s*/C22\s*\]",
                document.xref_get_key(xref, "Encoding/Differences")[1],
            )
            if not (ansi or overline):
                continue
            try:
                changes = _verified_publisher_letters(document.extract_font(xref)[-1])
            except (
                AttributeError,
                KeyError,
                TypeError,
                ValueError,
                IndexError,
                EOFError,
                AssertionError,
            ):
                continue
            changes = {
                code: value
                for code, value in changes.items()
                if (code == 1) == bool(overline)
            }
            if not changes:
                continue
            _install_symbol_map(document, xref, changes)


def _recover_embedded_symbol_encoding(document, xref, name):
    """Verify named symbol slots before splitting prose and formula runs.

    Use the PDF Differences array first. Only consult the embedded encoding
    if the PDF specifies neither an explicit mapping nor a base encoding.
    """
    face = name.split("+")[-1]
    if not re.fullmatch(
        r"Universal-GreekwithMathPi|MathematicalPi-(?:One|Two|Three|Four|Five|Six)|EuropeanPi-Two|AIPCustomPi|MTEX",
        face,
    ):
        return False
    if document.xref_get_key(xref, "ToUnicode")[0] != "null":
        return False
    encoding_type = document.xref_get_key(xref, "Encoding")
    differences = document.xref_get_key(xref, "Encoding/Differences")
    if face == "MTEX" and not (
        differences[0] == "array" and "/integraltext" in differences[1]
    ):
        return False
    if encoding_type[0] != "null" and (
        document.xref_get_key(xref, "Encoding/BaseEncoding")[0] != "null"
        or differences[0] != "array"
    ):
        return False
    try:
        _, ext, _, program = document.extract_font(xref)
        if ext != "cff":
            return False
        verified = _verified_outlines(program, _MATH_OUTLINES)
        if not verified:
            return False
        cff = CFFFontSet()
        cff.decompile(BytesIO(program), None)
        if len(cff.fontNames) != 1 or cff.fontNames[0].split("+")[-1] != face:
            return False
        if differences[0] == "array" and differences[1] != "[]":
            changes = _verified_math_codes(
                encoding_type, differences[1], verified, None
            )
            if not changes:
                return False
            _install_symbol_map(document, xref, changes)
            return True
        encoding = cff[cff.fontNames[0]].Encoding
        if not isinstance(encoding, list) or len(encoding) != 256:
            return False
        codes = {
            code: n for code, n in enumerate(encoding) if n not in {".notdef", "space"}
        }
        if not codes or not set(codes.values()) <= set(verified):
            return False
        text = {code: verified[n] for code, n in codes.items()}
    except (
        KeyError,
        TypeError,
        ValueError,
        IndexError,
        AttributeError,
        AssertionError,
        EOFError,
        OverflowError,
    ):
        return False
    _install_symbol_map(document, xref, text)
    return True


def _publisher_greek_alphabet(document, xref, name):
    if (
        name.split("+")[-1] not in {"AdvTTcd7bcd39", "AdvP0004"}
        or document.xref_get_key(xref, "ToUnicode")[0] != "null"
        or document.xref_get_key(xref, "Encoding") != ("name", "/WinAnsiEncoding")
    ):
        return False
    try:
        glyphs = _verified_outlines(document.extract_font(xref)[-1], _MATH_OUTLINES)
    except (
        KeyError,
        IndexError,
        ValueError,
        OverflowError,
        EOFError,
        TypeError,
        AttributeError,
        AssertionError,
    ):
        return False
    letters = {
        ord(key): ord(value)
        for key, value in glyphs.items()
        if len(key) == 1 and value in "±ΔΓαδϕκλμπστω"
    }
    if not letters:
        return False
    _install_symbol_map(document, xref, letters)
    return True


def restore_scientific_symbol_maps(document, pages) -> bool:
    """Supply missing text mappings for legacy Type 1 symbol fonts.

    The embedded ChemBats2 001.000 glyphs at 40 and 41 draw plus/minus and
    equals despite their ASCII parenthesis names. With no ToUnicode, the
    apparent parentheses break both formula detection and prose validation.
    Require the original font program, metrics and encoding. Change only the
    in-memory extraction map, never the glyphs, widths or input file.
    """
    import re

    seen = set()
    changed = False
    for number in pages:
        for xref, _, kind, name, *_ in document[number].get_fonts():
            if not xref or xref in seen or kind not in {"Type1", "Type3"}:
                continue
            seen.add(xref)
            if kind == "Type3":
                # Recover words before segmentation, not just in exported
                # text. Leave math-only bitmap slots for the rendering pass.
                words = {
                    k: v
                    for k, v in _bitmap_tex_symbols(document, xref).items()
                    if isinstance(v, str)
                }
                if words:
                    _install_symbol_map(document, xref, words)
                    changed = True
                continue
            if _publisher_greek_alphabet(
                document, xref, name
            ) or _recover_embedded_symbol_encoding(document, xref, name):
                changed = True
                continue
            if name.split("+")[-1] != "ChemBats2":
                continue
            if document.xref_get_key(xref, "ToUnicode")[0] != "null":
                continue
            program = document.extract_font(xref)[-1] or b""
            header = program[:4096]
            if not all(
                item in header
                for item in (
                    b"/FullName (ChemBats2)",
                    b"/version (001.000)",
                    b"dup 40 /parenleft put",
                    b"dup 41 /parenright put",
                )
            ):
                continue
            widths = document.xref_get_key(xref, "Widths")[1]
            if document.xref_get_key(xref, "FirstChar")[1] != "0" or re.findall(
                r"\d+", widths
            )[40:42] != ["780", "780"]:
                continue
            cmap = document.get_new_xref()
            document.update_object(cmap, "<<>>")
            document.update_stream(
                cmap,
                b"""/CIDInit /ProcSet findresource begin
12 dict begin begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /ChemBats-UCS def /CMapType 2 def
1 begincodespacerange <00> <FF> endcodespacerange
4 beginbfchar
<28> <00B1>
<29> <003D>
<2B> <002B>
<2D> <2212>
endbfchar endcmap CMapName currentdict /CMap defineresource pop end end""",
            )
            document.xref_set_key(xref, "ToUnicode", f"{cmap} 0 R")
            changed = True
    return changed


def repair_letterlike_aliases(font, spec) -> None:
    """Read a prose letter mislabelled as its styled form in ToUnicode.

    A publisher may use the same Unicode value for an ordinary capital
    in a byline and a distinct script letter in an equation. Require
    agreement of the ASCII slot, explicit encoding, embedded glyph name,
    surrounding alphabet and advance. Never modify the PDF font resource.
    """
    if getattr(font, "_pdf2zh_alias_checked", False):
        return
    font._pdf2zh_alias_checked = True
    mapping = getattr(getattr(font, "unicode_map", None), "cid2unichr", None)
    if (
        not mapping
        or "Encoding" not in spec
        or literal_name(spec.get("Subtype")) != "Type1"
    ):
        return
    encoding = getattr(font, "cid2unicode", {})
    letters = {
        n: chr(n)
        for n in range(65, 123)
        if chr(n).isalpha() and encoding.get(n) == chr(n)
    }
    pending = {
        n: ch
        for n, ch in letters.items()
        if MATH_LETTER.fullmatch(mapping.get(n) or "")
        and unicodedata.normalize("NFKC", mapping[n]) == ch
    }
    if not pending or sum(mapping.get(n) == ch for n, ch in letters.items()) < 16:
        return
    descriptor = dict_value(spec.get("FontDescriptor", {}))
    if "FontFile3" not in descriptor:
        return
    try:
        stream = stream_value(descriptor["FontFile3"])
        if literal_name(stream.get("Subtype")) != "Type1C":
            return
        data = stream.get_data()
        if not data or len(data) > 2_000_000:
            return
        cff = CFFFontSet()
        cff.decompile(BytesIO(data), None)
        if len(cff.fontNames) != 1:
            return
        face = cff[cff.fontNames[0]]
        if "ROS" in face.rawDict or tuple(face.FontMatrix) != (
            0.001,
            0,
            0,
            0.001,
            0,
            0,
        ):
            return
        recovered = {}
        for n, ch in pending.items():
            if ch not in face.CharStrings or n not in font.widths:
                continue
            glyph = face.CharStrings[ch]
            pen = RecordingPen()
            glyph.draw(pen)
            if pen.value and abs(glyph.width - font.widths[n]) <= 1:
                recovered[n] = ch
        mapping.update(recovered)
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        IndexError,
        EOFError,
        AssertionError,
        OverflowError,
        RuntimeError,
    ):
        return


def repair_stix_replacement_mapping(font, spec) -> None:
    """Expose one known STIX horizontal glyph hidden by a broken ToUnicode.

    Some publisher PDFs map ``uniE0D5`` in STIXNonUnicode-Regular to U+FFFD,
    even though their explicit Encoding still identifies the source glyph.
    STIX calls it a single long chemical bond (Unicode L2/09-208, p. 20).
    Use an em dash as its readable text surrogate, including when the publisher
    uses this glyph for prose punctuation. This is not a canonical Unicode
    equivalence. Protected chemical drawings still render the original CID,
    width and font program; no PDF font resource is rewritten.

    Only the replacement-character mapping is repaired. Valid Unicode values,
    other fonts, and every other private-use glyph remain authoritative.
    """
    if literal_name(spec.get("Subtype")) != "Type1":
        return
    name = literal_name(spec.get("BaseFont"))
    if name.split("+")[-1] != "STIXNonUnicode-Regular":
        return
    if "Encoding" not in spec or "ToUnicode" not in spec:
        return
    mapping = getattr(getattr(font, "unicode_map", None), "cid2unichr", None)
    encoding = getattr(font, "cid2unicode", {})
    if not isinstance(mapping, dict):
        return
    for cid, text in mapping.items():
        if text == "\ufffd" and encoding.get(cid) == "\ue0d5":
            mapping[cid] = "\u2014"


def publisher_ligature(text: str, fontname) -> str:
    """Read private ligatures only in the corresponding publisher font bank.

    Other fonts use the same private code points for unrelated glyphs. Keep
    the original CID and font in the PDF, even for a recognized text glyph.
    """
    if len(text) != 1 or not "\ue000" <= text <= "\uf8ff":
        return text
    if isinstance(fontname, bytes):
        fontname = fontname.decode("ascii", errors="replace")
    bank = re.fullmatch(
        r"(?:[A-Z]{6}\+)?AdvOT[0-9a-fA-F]{8}(?:\.I)?\+(e[01])",
        str(fontname or ""),
    )
    if not bank or ord(text) >> 8 != int(bank[1], 16):
        return text
    return {
        "\ue103": "fi",
        "\ue104": "fl",
        "\ue09a": "fj",
        "\ue09b": "fk",
        "\ue09d": "ft",
    }.get(text, text)


def _ligature_cmap(name: str, differences: str, data: bytes) -> bytes:
    """Use multi-character mappings only for confirmed publisher ligatures."""
    if not re.fullmatch(r"\[(?:\s*\d{1,3}\s*/uniE[01][0-9A-F]{2})+\s*\]", differences):
        return data
    for cid, glyph in re.findall(r"(\d{1,3})\s*/uni(E[01][0-9A-F]{2})", differences):
        private = chr(int(glyph, 16))
        replacement = publisher_ligature(private, name)
        if private == replacement or not 0 <= int(cid) <= 255:
            continue
        key = f"<{int(cid):02X}>".encode()
        old = (
            rb"(?m)^([ \t]*" + key + rb"[ \t]+)<" + glyph.encode() + rb">(?=[ \t]*\r?$)"
        )
        # Restrict replacements to a direct character map. Range endpoints,
        # already-correct values and unrelated font banks remain untouched.
        hit = re.search(old, data)
        if hit and data.rfind(b"beginbfchar", 0, hit.start()) > data.rfind(
            b"endbfchar", 0, hit.start()
        ):
            value = replacement.encode("utf-16-be").hex().upper().encode()
            data = (
                data[: hit.start()] + hit[1] + b"<" + value + b">" + data[hit.end() :]
            )
    return data


_TEX_TIMES_MAPS = {
    "TeX_Times_Math_Symbol": (
        "d367fbcd91106c60cfce7983656e596ed2551e7d0ef774b705e54ce1c79edde6",
        {
            **dict(enumerate("−·×∗÷⋄±∓⊕⊖⊗⊘⊙◯∘∙≍≡⊆⊇≤≥≼≽∼≈⊂⊃≪≫≺≻")),
            33: "→",
            59: "∅",
            128: "∠",
            129: "≅",
            130: "⋈",
            131: "⊨",
            132: "⇌",
            133: "(",
            134: ")",
            135: "+",
            136: "=",
            137: "[",
            138: "]",
        },
    ),
    "TeX_Times_Math_Italic": (
        "adb44d075a87da12b8d3a7e18ecf21d109eef6d8d2e6d424dd259e72f684608f",
        {**dict(enumerate("ΓΔΘΛΞΠΣΥΦΨΩαβγδεζηθικλμνξπρστυϕχ")), 59: ","},
    ),
    "TeX_Times_Roman": (
        "e1797e857844d0ce69bc831921492bc1015b9f51d53d3552fe21f72c23e3bf7e",
        {
            **dict(enumerate("ΓΔΘΛΞΠΣΥΦΨΩ")),
            11: "ff",
            12: "fi",
            13: "fl",
            14: "ffi",
            15: "ffl",
        },
    ),
}


def _tex_times_cmap(name, program, data):
    """Repair the simple array CMap of a verified legacy TeX font program.

    Some converters omit CID zero (minus) and label every Greek letter or
    mid-dot below 32 with U+FFFD. Keep all unverified entries unchanged.
    """
    if name not in _TEX_TIMES_MAPS or not data or len(data) > 4096 or not program:
        return data
    digest, symbols = _TEX_TIMES_MAPS[name]
    if hashlib.sha256(program).hexdigest() != digest:
        return data
    array = re.search(
        rb"1\s+beginbfrange\s*<01>\s*<([0-9A-F]{2})>\s*\["
        rb"((?:\s*<[0-9A-F]{4,12}>)+)\s*\]\s*endbfrange",
        data,
    )
    if not array or data.count(b"beginbfrange") != 1 or b"beginbfchar" in data:
        return data
    entries = [b"FFFD", *re.findall(rb"<([0-9A-F]+)>", array[2])]
    if len(entries) != int(array[1], 16) + 1:
        return data
    for cid, symbol in symbols.items():
        if cid >= len(entries):
            continue
        old = entries[cid]
        if (
            old == b"FFFD"
            or (cid in {33, 59} and int(old, 16) == cid)
            or (
                128 <= cid <= 137
                and old
                in (
                    b"00660066",
                    b"006600660069",
                    b"00660066006C",
                    b"00D0",
                    b"00F0",
                    b"00DE",
                    b"00FE",
                    b"00BC",
                    b"00BD",
                )
            )
        ):
            entries[cid] = symbol.encode("utf-16-be").hex().upper().encode()
    return (
        data[: array.start()]
        + b"1 beginbfrange\n<00><"
        + array[1]
        + b">[\n"
        + b"\n".join(b"<" + entry + b">" for entry in entries)
        + b"\n]endbfrange"
        + data[array.end() :]
    )


_TEX_GREEK = {
    "Gamma1": "Γ",
    "Delta1": "Δ",
    "Theta1": "Θ",
    "Lambda1": "Λ",
    "Pi1": "Π",
    "Sigma1": "Σ",
    "Phi1": "Φ",
    "Psi1": "Ψ",
    "Omega1": "Ω",
    "mu": "μ",
    "epsilon1": "ϵ",
    "lscript": "ℓ",
}
_TEX_EXTENSIONS = {
    "contintegral": "∮",
    "parenleft": "(",
    "parenright": ")",
    "bracketleft": "[",
    "bracketright": "]",
    "integral": "∫",
    "summation": "∑",
    "union": "⋃",
    "logicaland": "⋀",
    "logicalor": "⋁",
    "product": "∏",
    "radical": "√",
    "braceleft": "{",
    "braceright": "}",
    "slash": "/",
    "angleleft": "⟨",
    "angleright": "⟩",
    "angbracketleft": "⟨",
    "angbracketright": "⟩",
    "circlemultiply": "⊗",
    "floorleft": "⌊",
    "floorright": "⌋",
    "ceilingleft": "⌈",
    "ceilingright": "⌉",
    "vextendsingle": "⏐",
    "vextenddouble": "‖",
    "tildewide": "˜",
    "tildewider": "˜",
    "tildewidest": "˜",
    "bracehtipdownleft": "⏞",
    "bracehtipdownright": "⏞",
    "bracehtipupleft": "⏟",
    "bracehtipupright": "⏟",
}
_TEX_PIECES = {
    "radicalbt": "⎷",
    "radicalvertex": "⏐",
    "radicaltp": "┌",
    "parenlefttp": "⎛",
    "parenleftex": "⎜",
    "parenleftbt": "⎝",
    "parenrighttp": "⎞",
    "parenrightex": "⎟",
    "parenrightbt": "⎠",
    "bracketlefttp": "⎡",
    "bracketleftex": "⎢",
    "bracketleftbt": "⎣",
    "bracketrighttp": "⎤",
    "bracketrightex": "⎥",
    "bracketrightbt": "⎦",
    "bracelefttp": "⎧",
    "braceleftmid": "⎨",
    "braceleftbt": "⎩",
    "bracerighttp": "⎫",
    "bracerightmid": "⎬",
    "bracerightbt": "⎭",
    "braceex": "⎪",
}
_MATH_FONT_NAMES = {
    "star": "⋆",
    "prime": "′",
    "angbracketleft": "⟨",
    "angbracketright": "⟩",
    "bracketangleleft": "⟨",
    "bracketangleright": "⟩",
    "greatermuch": "≫",
    "lessmuch": "≪",
    "mapsto": "↦",
    "bardbl": "‖",
    "latticetop": "⊤",
    "negationslash": "∕",
    "vector": "⃗",
    "similarequal": "≃",
}


def _named_math_symbol(face, key):
    """Map a certified font's explicit PostScript symbol name, never a raw CID."""
    if key in _TEX_PIECES:
        return _TEX_PIECES[key]
    if face.startswith(("MTEX", "CMEX")):
        base = re.sub(r"(?:display|text|bigg?|Bigg?)$", "", key)
        if base in _TEX_EXTENSIONS:
            return _TEX_EXTENSIONS[base]
    if face in {"MTMI", "RMTMI", "RMTMIB"} and key in _TEX_GREEK:
        return _TEX_GREEK[key]
    if key in _MATH_FONT_NAMES:
        return _MATH_FONT_NAMES[key]
    try:
        return name2unicode(key)
    except (KeyError, ValueError):
        return None


def _merge_missing_tex_codes(original, explicit):
    """Complete a partial one-byte Unicode map using the embedded TeX encoding.

    Existing text wins over font conventions. Only missing and replacement
    characters are filled. Reject variable-width and multi-character maps so
    they never get flattened into a one-byte replacement.
    """
    if (
        not explicit
        or not 0 < len(original) <= 24576
        or b"usecmap" in original
        or not re.search(
            rb"begincodespacerange\s*<00>\s*<[Ff]{2}>\s*endcodespacerange", original
        )
    ):
        return {}
    table = FileUnicodeMap()
    CMapParser(table, BytesIO(original)).run()
    values = {}
    for code, text in table.cid2unichr.items():
        if not 0 <= code <= 255 or len(text) != 1 or ord(text) > 0xFFFF:
            return {}
        values[code] = ord(text)
    if not values:
        return {}
    additions = {
        code: value
        for code, value in explicit.items()
        if (
            values.get(code, 0xFFFD) == 0xFFFD
            or 0xF8EB <= values.get(code, 0) <= 0xF8FE
            and value in {ord(piece) for piece in _TEX_PIECES.values()}
        )
        and 0 <= code <= 255
        and 32 <= value <= 0xFFFF
        and not 0xD800 <= value <= 0xF8FF
    }
    values.update(additions)
    return values if additions and len(values) <= 256 else {}


def _math_time_codes(name, program):
    """Read explicit Type 1 glyph names from MathTime or CM extension fonts."""
    face = name.split("+")[-1]
    if (
        face not in {"MTMI", "RMTMI", "MTEX", "CMEX7", "CMEX8", "CMEX9", "CMEX10"}
        or not program
    ):
        return {}
    header = program[:32768].split(b"eexec", 1)[0]
    vendor = (
        b"American Mathematical Society"
        if face.startswith("CMEX")
        else b"The TeXplorators"
    )
    if (
        not header.startswith(b"%!PS-AdobeFont-1.")
        or not re.search(
            rb"/FontName\s+/(?:[A-Z]{6}\+)?" + face.encode() + rb"\s", header
        )
        or not re.search(rb"/Encoding\s+256\s+array", header)
        or vendor not in header
    ):
        return {}
    values = {}
    for code, label in re.findall(
        rb"\bdup\s+(\d{1,3})\s+/([A-Za-z0-9]+)\s+put\b", header
    ):
        cid = int(code)
        if cid > 255 or cid in values:
            return {}
        key = label.decode("ascii")
        char = _named_math_symbol(face, key)
        if not char or len(char) != 1 or not 0x20 <= ord(char) <= 0xFFFF:
            return {}
        values[cid] = ord(char)
    if not values or len(values) > 100:
        return {}
    return values


_TEX_CFF_FACE_RE = re.compile(
    r"(?:[A-Z]{6}\+)?(R?MTMI|RMTMIB|MTEX|MTSY|CMEX(?:7|8|9|10)|Harding-Regular[0-9]?)"
)


def _complete_named_differences(face, differences, glyph_names, original):
    """Fill gaps, never remap readable characters in a partial Unicode map.

    A Type 1C subset can reorder glyphs relative to its built-in encoding.
    The PDF Differences array supplies the mapping from bytes to glyph names.
    Both the explicit name and the glyph program must be present.
    """
    if len(differences) > 4096 or not re.fullmatch(
        r"\[\s*\d{1,3}(?:\s*/[A-Za-z0-9]+|\s+\d{1,3})+\s*\]", differences
    ):
        return {}
    values = {}
    if original is not None:
        if (
            not 0 < len(original) <= 24576
            or b"usecmap" in original
            or not re.search(
                rb"begincodespacerange\s*<[\da-fA-F]{2}>\s*<[\da-fA-F]{2}>\s*endcodespacerange",
                original,
            )
        ):
            return {}
        table = FileUnicodeMap()
        CMapParser(table, BytesIO(original)).run()
        for cid, char in table.cid2unichr.items():
            if not 0 <= cid <= 255 or len(char) != 1 or ord(char) > 0xFFFF:
                return {}
            values[cid] = ord(char)
    changed = False
    seen = set()
    for token in re.findall(r"/[A-Za-z0-9]+|\d+", differences):
        if token.isdecimal():
            cid = int(token)
            continue
        key = token[1:]
        if cid > 255 or cid in seen or key not in glyph_names:
            return {}
        seen.add(cid)
        if cid not in values or values[cid] == 0xFFFD or values[cid] < 32:
            char = _named_math_symbol(face, key)
            if (
                char
                and len(char) == 1
                and 32 <= ord(char) <= 0xFFFF
                and not 0xD800 <= ord(char) <= 0xF8FF
            ):
                values[cid] = ord(char)
                changed = True
            elif original is None:
                return {}
        cid += 1
    return values if changed else {}


def _complete_cff_math_map(name, program, differences, original):
    match = _TEX_CFF_FACE_RE.fullmatch(name)
    if (
        not match
        or not program
        or len(program) > 3_000_000
        or not differences.startswith("[")
    ):
        return {}
    face = match[1]
    cff = CFFFontSet()
    cff.decompile(BytesIO(program), None)
    if len(cff.fontNames) != 1 or cff.fontNames[0].split("+")[-1] != face:
        return {}
    embedded = cff[cff.fontNames[0]]
    notice = str(getattr(embedded, "Notice", ""))
    if face.startswith("CMEX"):
        if "American Mathematical Society" not in notice:
            return {}
    elif face.startswith("Harding"):
        if "Harding" not in notice or "Commercial Type" not in notice:
            return {}
    elif "The TeXplorators" not in notice and "Publish or Perish and Y&Y" not in notice:
        return {}
    return _complete_named_differences(
        face, differences, embedded.CharStrings, original
    )


# The private-use codes alone do not identify a symbol. Check both the
# text mapping and the actual TrueType glyph in an identity-mapped subset.
_SYMBOL_MT_OUTLINES = {
    (0xF077, "8c40bc15de25bc546edc9c58"): "ω",
    (0xF044, "f3a82366bdda1c446c61050b"): "Δ",
    (0xF047, "98a3dfd6e6d1e222fa9f4c8d"): "Γ",
    (0xF070, "121e4639599f258c812e3bde"): "π",
    (0xF0A2, "823c530230765dd0742609f1"): "′",
}


def _symbol_mt_cmap(program, mapping):
    """Replace only individually verified private-use bfchar destinations."""
    if (
        not mapping
        or len(mapping) > 32768
        or not program
        or len(program) > 4_000_000
        or not program.startswith(b"\x00\x01\x00\x00")
        or b"beginbfrange" in mapping
        or mapping.count(b"beginbfchar") != 1
        or mapping.count(b"endbfchar") != 1
    ):
        return mapping
    before, _, table = mapping.partition(b"beginbfchar")
    table, _, after = table.partition(b"endbfchar")
    entry = re.compile(rb"(<([a-fA-F0-9]{4})>\s*<)([a-fA-F0-9]{4})>")
    if entry.sub(b"", table).strip() or b"<F0" not in table.upper():
        return mapping
    try:
        with TTFont(BytesIO(program), lazy=True) as font:
            if font["head"].unitsPerEm != 2048:
                return mapping
            loc = font["loca"].locations
            glyphs = font.getTableData("glyf")
    except Exception:
        # A malformed optional font must not prevent rendering its PDF.
        return mapping

    def replace(match):
        gid, code = int(match[2], 16), int(match[3], 16)
        if gid + 1 >= len(loc) or not 0 <= loc[gid] < loc[gid + 1] <= len(glyphs):
            return match[0]
        outline = glyphs[loc[gid] : loc[gid + 1]]
        symbol = _SYMBOL_MT_OUTLINES.get(
            (code, hashlib.sha256(outline).hexdigest()[:24])
        )
        if not symbol:
            return match[0]
        return match[1] + f"{ord(symbol):04X}>".encode("ascii")

    return before + b"beginbfchar" + entry.sub(replace, table) + b"endbfchar" + after


def _restore_symbol_mt(document, xref):
    enc = document.xref_get_key(xref, "Encoding")
    desc = document.xref_get_key(xref, "DescendantFonts")
    mode, ref = document.xref_get_key(xref, "ToUnicode")
    if enc != ("name", "/Identity-H") or mode != "xref" or desc[0] != "array":
        return
    match = re.fullmatch(r"\[\s*(\d+)\s+0\s+R\s*\]", desc[1])
    if not match or document.xref_get_key(int(match[1]), "CIDToGIDMap") != (
        "name",
        "/Identity",
    ):
        return
    original = document.xref_stream(int(ref.split()[0]))
    mapped = _symbol_mt_cmap(document.extract_font(xref)[-1], original)
    if original != mapped:
        new = document.get_new_xref()
        document.update_object(new, "<<>>")
        document.update_stream(new, mapped)
        document.xref_set_key(xref, "ToUnicode", f"{new} 0 R")


def _embedded_math_extensions(name, program, differences):
    """Expand only size variants confirmed by both Type 1 encodings."""
    if (
        name.split("+")[-1] not in {"BLEX", "MTEX"}
        or not program
        or len(differences) > 512
    ):
        return {}
    if not re.fullmatch(r"\[\s*\d+(?:/\w+|\s+\d+)+\]", differences):
        return {}
    named = {
        int(k): v.decode("ascii")
        for k, v in re.findall(
            rb"\bdup\s+(\d{1,3})\s+/([A-Za-z]+)\s+put\b",
            program[:32768].split(b"eexec", 1)[0],
        )
    }
    meanings = {
        "parenleft": "(",
        "parenright": ")",
        "bracketleft": "[",
        "bracketright": "]",
        "radical": "√",
        "integral": "∫",
        "summation": "∑",
        "vextendsingle": "⏐",
    }
    result = {}
    for token in re.findall(r"/\w+|\d+", differences):
        if token.isdecimal():
            code = int(token)
            continue
        base = re.sub(r"(?:[Bb]igg?|display|text)$", "", token[1:])
        if (
            code > 255
            or code in result
            or base not in meanings
            or not (
                named.get(code) == token[1:]
                or (
                    code not in named
                    and token[1:] in named.values()
                    and name.split("+")[-1] == "BLEX"
                    and b"Richard J. Kinch" in program[:4096]
                )
            )
        ):
            return {}
        result[code] = ord(meanings[base])
        code += 1
    return result


def _encoded_cmex_codes(name, program, differences):
    """Require agreement between the PDF and the embedded AMS encoding."""
    if not re.fullmatch(r"(?:[A-Z]{6}\+)?CMEX(?:7|8|9|10)", name):
        return {}
    built_in = _math_time_codes(name, program)
    if not built_in:
        return {}
    named = {
        int(code): glyph.decode("ascii")
        for code, glyph in re.findall(
            rb"\bdup\s+(\d{1,3})\s+/([A-Za-z0-9]+)\s+put\b",
            program[:32768].split(b"eexec", 1)[0],
        )
    }
    explicit = _complete_named_differences(
        name.split("+")[-1], differences, set(named.values()), None
    )
    if not explicit or any(
        built_in.get(cid) != value for cid, value in explicit.items()
    ):
        return {}
    return explicit


# Several legacy symbol fonts use arbitrary Latin glyph names. Restrict
# text extraction to exact font programs and visually verified byte codes.
_MATH_PROGRAM_MAPS = {
    (
        "Mathematica1",
        "ed8007b5b25f2cf7345fdf421dfe60202ee49447c84cc65d11fd4d52dfa953ac",
    ): {119: "ω"},
    (
        "Mathematica1-Bold",
        "e35f0a877f703a1cb4255dd2c724cd91ca47e0069fa732c055dcdb426cc7ca40",
    ): {43: "+", 45: "−"},
    (
        "Mathematica1Mono-Bold",
        "9e24583cdcdbd96d55f4f9fd58f63f7d11a954fa041adac557a0ae1eabddfac1",
    ): {
        42: "*",
        43: "+",
        45: "−",
        60: "<",
        61: "=",
        62: ">",
        68: "Δ",
        103: "γ",
        109: "μ",
        110: "ν",
        112: "π",
        119: "ω",
        138: "==",
        174: "→",
    },
    (
        "Mathematica2-Bold",
        "d780cca36dbe50726b5e41fb88717b490b323266a6d0fa46dde51c8f408fdbcf",
    ): {72: "(", 76: ")", 144: "/"},
    (
        "Mathematica2Mono-Bold",
        "0cc298c6f2a487bffd6f799d1947d67acc38579ca171da7973924e687f2e3383",
    ): {
        56: "{",
        58: "{",
        60: "}",
        62: "}",
        64: "[",
        65: "[",
        66: "[",
        68: "]",
        69: "]",
        70: "]",
        72: "(",
        73: "(",
        76: ")",
        77: ")",
        80: "⟦",
        84: "⟧",
        144: "/",
    },
    (
        "Mathematica3",
        "497d4b1f713fd3dafaa2530a7733cd2a0cf1106fb24b55d7cdc1d77abfcecb76",
    ): {182: "ε", 224: "■", 230: "●", 242: "▲"},
    (
        "Mathematica3Mono-Bold",
        "891f9e60948f7cff9f75f2a66289ae21143253c2e219ba8c24a1d87a93f92805",
    ): {182: "ε"},
}

_BITMAP_WORD_GLYPHS = {
    (21, "e584d9b53747341546473808bccf42e2bbf88bfd6f6d6b6086af363bdccce6d1"): "–",
    (27, "5e4921f69596183b754fecf657a4eca3c6f0c0af135a5ceb74d26ef8cb8fb8c9"): "ff",
    (28, "d3f120c6cf200abae79ca67fe99046aa66bf8abf22f118b97e1e88a6fe7e15b6"): "fi",
    (29, "6cb8c21e37893ac76df8105836d69adb99c50309d06b91fff36f4c48c1e40b6c"): "fl",
    (30, "42c78b45f525a02bcf5c46078377e0c780c07fd4ebfddb018186bee1cfee3548"): "ffi",
    (255, "210e4185a6dc5187a18427749abf9f75bdccb47bd316c5497ab18a99957fcf12"): "ß",
    (27, "81ff72625939992524448b9849bcc3f7fd12e6a78a32520c665ff48aba8ff98c"): "ff",
    (29, "630fdb33c0e00a0fa5ad8a4e1a048168aa26ff5f36f0b8acf5e743c0a3f845b6"): "fl",
    (29, "f9c7f7cd2a1e5f8d73206cf116d4feb1de727d78b0aa6b4daae5d57e0d5c89ec"): "fl",
    (30, "ba2f71c5a514cfd1c2ca211ef54d4dbb1a815db2b5c90e67c83dd0148e53be7c"): "ffi",
}


def _bitmap_tex_symbols(document, xref):
    """Recognize original TeX bitmap glyphs, independently of the subset name.

    Numeric Type 3 glyph names carry no Unicode semantics. In particular
    slot 61 can be a slash in math italic or an equals sign in roman.
    Match the complete decoded glyph program including metrics and pixels.
    Never replace a publisher-supplied text map.
    """
    if document.xref_get_key(xref, "ToUnicode")[0] != "null":
        return {}
    mode, encoding = document.xref_get_key(xref, "Encoding/Differences")
    if mode != "array":
        return {}
    known = {
        22: ("μ", "0c4e8772c27ab89535906948f211acf7f4d04abd3d15f31ccf08ce10297d1f84"),
        58: (".", "c5ec595572873172cad1e404823c9c88c47a12de27aba1c131b7f7b0453fa948"),
        61: ("/", "a8157a25ecec7430ce2041b9826d10c818e2cea8f399e3cd3305adb7a667a971"),
    }
    result = {}
    slot = -1
    for part in re.findall(r"/[^\s/\[\]]+|\d+", encoding):
        if not part.startswith("/"):
            slot = int(part)
            continue
        letter = slot in {21, 27, 28, 29, 30, 255} and part == f"/a{slot}"
        if letter or slot in known and part == f"/{slot}":
            kind, ref = document.xref_get_key(xref, "CharProcs/" + part[1:])
            if kind == "xref":
                glyph = int(ref.split()[0])
                try:
                    data = document.xref_stream(glyph)
                except (ValueError, RuntimeError, IndexError):
                    data = None
                if data:
                    digest = hashlib.sha256(data).hexdigest()
                    if letter:
                        word = _BITMAP_WORD_GLYPHS.get((slot, digest))
                        if word:
                            result[slot] = word
                    elif digest == known[slot][1]:
                        result[slot] = ord(known[slot][0])
        slot += 1
    return result


_OUTLINE_MATH_FACE = re.compile(
    r"(?:[A-Z]{6}\+)?(?:Adv(?:P(?:40271B|48E673|3EDAA1|3E46BD|3E11FA|697C|3EAA99|7DA6|414BFB|4C4E(?:74|46|51|59)|S(?:MP10|4731B1|4721B4|44A44B|3FDD77))"
    r"|TT[0-9a-fA-F]{8}\.I|T377|MacMthSyN)|RMTMI|MTEX|CM(?:SY|MI|EX)(?:6|7|8|9|10)|SymbolMT[23]?|BLEX|EuclidExtra2|RBLMI|MTSYN|MnSymbol(?:7|9|10)|MSBM10|stmary7|MathPackTen|Mathematica7|MathematicalPi-(?:One|Two|Three|Four|Five|Six))",
)


def _outline_math_map(document, xref, name):
    """Use one outline + encoding proof for both context and searchable output."""
    try:
        glyphs = _verified_outlines(document.extract_font(xref)[-1], _MATH_OUTLINES)
        mode, ref = document.xref_get_key(xref, "ToUnicode")
        if not glyphs or mode not in ("xref", "null"):
            return {}
        original = document.xref_stream(int(ref.split()[0])) if mode == "xref" else None
        changes = _verified_math_codes(
            document.xref_get_key(xref, "Encoding"),
            document.xref_get_key(xref, "Encoding/Differences")[1],
            glyphs,
            original,
        )
        if not changes:
            changes = _restore_outline_aliases(
                name.split("+")[-1],
                document.xref_get_key(xref, "Encoding/Differences")[1],
                glyphs,
                original,
            )
    except (
        RuntimeError,
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        IndexError,
        EOFError,
        AssertionError,
        OverflowError,
    ):
        return {}
    return changes


def verified_math_mappings(document, pages):
    """Read-only mirrors keyed by PDF font object, never by subset name alone."""
    result = {}
    seen = set()
    for number in pages:
        for xref, ext, kind, name, *_ in document[number].get_fonts():
            if not xref or xref in seen:
                continue
            seen.add(xref)
            if (ext, kind) == ("ttf", "Type0") and document.xref_get_key(
                xref, "Encoding"
            ) == ("name", "/Identity-H"):
                # The output stream also contains prior mappings that
                # have not been verified against the embedded outlines.
                changes = verified_ttf_map(document, xref, name, changes_only=True)
                if changes:
                    result[xref] = changes
                continue
            if (ext, kind) != ("cff", "Type1") or not _OUTLINE_MATH_FACE.fullmatch(
                name
            ):
                continue
            changes = _outline_math_map(document, xref, name)
            if changes:
                result[xref] = {
                    code: chr(symbol) if isinstance(symbol, int) else symbol
                    for code, symbol in changes.items()
                }
    return result


def subset_preserving_encodings(document):
    """Keep source text operands compatible with their original fonts.

    The fallback subsetter can rewrite a simple TrueType font as a Type0
    font with Identity-H, without rewriting any text strings. This consumes
    two bytes per character instead of one. The same problem arises for a
    composite font using a custom encoding. Restore only affected font
    dictionaries, including fonts reached through nested Form XObjects.
    """
    protected = {}
    faces = {}
    for page in range(document.page_count):
        for ref, ext, subtype, name, _, encoding, *_ in document.get_page_fonts(
            page, full=True
        ):
            if (
                ref <= 0
                or ref in faces
                or ext not in {"ttf", "otf", "woff", "woff2"}
                or (len(name) > 6 and name[6] == "+")
            ):
                continue
            faces[ref] = name
            if subtype != "Type0" or encoding != "Identity-H":
                protected[ref] = document.xref_object(ref, compressed=True)
    # A name-based subsetter cannot distinguish two different programs
    # with the same family/style or PostScript name. This happens when
    # an existing subset lacks its prefix and a new font is added for
    # the translation. The same character may have different glyph IDs.
    aliases = {}
    incomplete = set()
    for ref, name in faces.items():
        program = document.extract_font(ref)[-1]
        if not program:
            incomplete.add(ref)
            continue
        try:
            with TTFont(BytesIO(program), lazy=True) as face:
                if "post" not in face:
                    incomplete.add(ref)
                    continue
                if len(faces) == 1:
                    continue
                names = [
                    name,
                    face["name"].getDebugName(4),
                    face["name"].getDebugName(6),
                ]
        except MemoryError:
            raise
        except Exception:
            incomplete.add(ref)
            continue
        fingerprint = hashlib.sha256(program).digest()
        for alias in names:
            if alias:
                aliases.setdefault(alias[:33], {})[ref] = fingerprint
    for entries in aliases.values():
        if len(set(entries.values())) > 1:
            for ref in entries:
                protected[ref] = document.xref_object(ref, compressed=True)
    try:
        # PyMuPDF's fallback skips tagged subsets. Some embedded subsets
        # omit both the tag and the post table required by fontTools.
        # Mark just those faces during subsetting, even in nested forms.
        for ref in incomplete:
            protected[ref] = document.xref_object(ref, compressed=True)
            document.xref_set_key(ref, "BaseFont", f"/PDFZHO+Preserved{ref}")
        document.subset_fonts(fallback=True)
    finally:
        for ref, original in protected.items():
            if document.xref_object(ref, compressed=True) != original:
                document.update_object(ref, original)


def restore_preserved_font_maps(document, pages):
    """Make preserved math and ligatures searchable after reflow."""
    seen = set()
    for number in pages:
        for xref, ext, kind, name, *_ in document[number].get_fonts():
            if not xref or xref in seen:
                continue
            seen.add(xref)
            if kind == "Type3":
                mapping = _bitmap_tex_symbols(document, xref)
                if mapping:
                    _install_symbol_map(document, xref, mapping)
                continue
            if kind == "Type0" and ext == "ttf" and name.split("+")[-1] == "SymbolMT":
                _restore_symbol_mt(document, xref)
            if kind == "Type0" and ext == "ttf":
                restore_verified_ttf(document, xref, name)
            if kind != "Type1":
                continue
            if (
                ext == "pfa"
                and name.startswith("Mathematica")
                and document.xref_get_key(xref, "Encoding")[0] == "null"
                and document.xref_get_key(xref, "ToUnicode")[0] == "null"
            ):
                program = document.extract_font(xref)[-1]
                mapping = _MATH_PROGRAM_MAPS.get(
                    (name, hashlib.sha256(program or b"").hexdigest())
                )
                if mapping:
                    _install_symbol_map(document, xref, mapping)
                continue
            if (
                ext == "pfa"
                and name.split("+")[-1].startswith("CMEX")
                and document.xref_get_key(xref, "ToUnicode")[0] == "null"
                and document.xref_get_key(xref, "Encoding/Differences")[0] == "array"
            ):
                changes = _encoded_cmex_codes(
                    name,
                    document.extract_font(xref)[-1],
                    document.xref_get_key(xref, "Encoding/Differences")[1],
                )
                if changes:
                    _install_symbol_map(document, xref, changes)
                continue
            if (
                ext == "pfa"
                and name == "TeX_CM_Maths_Symbols"
                and document.xref_get_key(xref, "ToUnicode")[0] == "null"
                and document.xref_get_key(xref, "Encoding")[0] == "null"
            ):
                # The embedded code 3 is a raised math asterisk in this
                # Type 1 program. Do not infer glyph meanings from the
                # generic names C1, C2, C3 in other subsets.
                program = document.extract_font(xref)[-1]
                if (
                    program
                    and b"dup 3 /C3 put" in program
                    and hashlib.sha256(program).hexdigest()
                    == "03f6ad202bb073191a37b1c5124d9f78d4223cc0d6c80335fd8b51860303708a"
                ):
                    _install_symbol_map(document, xref, {3: ord("*")})
                continue
            if (
                ext == "pfa"
                and name.split("+")[-1] in {"MTEX", "BLEX"}
                and document.xref_get_key(xref, "ToUnicode")[0] in {"null", "xref"}
                and document.xref_get_key(xref, "Encoding/Differences")[0] == "array"
            ):
                changes = _embedded_math_extensions(
                    name,
                    document.extract_font(xref)[-1],
                    document.xref_get_key(xref, "Encoding/Differences")[1],
                )
                mode, ref = document.xref_get_key(xref, "ToUnicode")
                if mode == "xref" and changes:
                    changes = _merge_missing_tex_codes(
                        document.xref_stream(int(ref.split()[0])), changes
                    )
                if changes:
                    _install_symbol_map(document, xref, changes)
                continue
            if (
                ext == "pfa"
                and name.split("+")[-1]
                in {"MTEX", "MTMI", "RMTMI", "CMEX7", "CMEX8", "CMEX9", "CMEX10"}
                and document.xref_get_key(xref, "Encoding")[0] == "null"
                and document.xref_get_key(xref, "ToUnicode")[0] in {"xref", "null"}
            ):
                changes = _math_time_codes(name, document.extract_font(xref)[-1])
                mode, ref = document.xref_get_key(xref, "ToUnicode")
                if changes and mode == "xref":
                    try:
                        changes = _merge_missing_tex_codes(
                            document.xref_stream(int(ref.split()[0])), changes
                        )
                    except (
                        KeyError,
                        ValueError,
                        IndexError,
                        TypeError,
                        EOFError,
                        OverflowError,
                    ):
                        changes = {}
                if changes:
                    _install_symbol_map(document, xref, changes)
                continue
            if ext == "pfa" and name in _TEX_TIMES_MAPS:
                mode, ref = document.xref_get_key(xref, "ToUnicode")
                if (
                    mode != "xref"
                    or document.xref_get_key(xref, "Encoding")[0] != "null"
                ):
                    continue
                original = document.xref_stream(int(ref.split()[0]))
                mapped = _tex_times_cmap(
                    name, document.extract_font(xref)[-1], original
                )
                if original != mapped:
                    new = document.get_new_xref()
                    document.update_object(new, "<<>>")
                    document.update_stream(new, mapped)
                    document.xref_set_key(xref, "ToUnicode", f"{new} 0 R")
                continue
            if ext != "cff":
                continue
            if _publisher_greek_alphabet(
                document, xref, name
            ) or _recover_embedded_symbol_encoding(document, xref, name):
                continue
            if (
                name.split("+")[-1] == "CMEX7"
                and document.xref_get_key(xref, "ToUnicode")[0] == "null"
                and document.xref_get_key(xref, "Encoding")[0] == "null"
                and all(
                    document.xref_get_key(xref, k)[1] == "101"
                    for k in ("FirstChar", "LastChar")
                )
            ):
                program = document.extract_font(xref)[-1]
                if (
                    program
                    and hashlib.sha256(program).hexdigest()
                    == "e7db60600f533bcb932a4473bac92f54ba065567acba1d4eadb05a3929362fb5"
                ):
                    _install_symbol_map(document, xref, {101: ord("˜")})
                    continue
            if _TEX_CFF_FACE_RE.fullmatch(name):
                mode, ref = document.xref_get_key(xref, "ToUnicode")
                if mode in {"xref", "null"}:
                    try:
                        changes = _complete_cff_math_map(
                            name,
                            document.extract_font(xref)[-1],
                            document.xref_get_key(xref, "Encoding/Differences")[1],
                            (
                                document.xref_stream(int(ref.split()[0]))
                                if mode == "xref"
                                else None
                            ),
                        )
                    except (
                        KeyError,
                        IndexError,
                        TypeError,
                        ValueError,
                        EOFError,
                        AssertionError,
                        OverflowError,
                        AttributeError,
                    ):
                        changes = {}
                    if changes:
                        _install_symbol_map(document, xref, changes)
                        continue
            if _OUTLINE_MATH_FACE.fullmatch(name):
                changes = _outline_math_map(document, xref, name)
                if changes:
                    _install_symbol_map(document, xref, changes)
                continue
            if not re.fullmatch(
                r"(?:[A-Z]{6}\+)?AdvOT[0-9a-fA-F]{8}(?:\.I)?\+e[01]", name
            ):
                continue
            mode, ref = document.xref_get_key(xref, "ToUnicode")
            if mode != "xref":
                continue
            spec = document.xref_get_key(xref, "Encoding/Differences")[1]
            original = document.xref_stream(int(ref.split()[0]))
            if not original:
                continue
            mapped = _ligature_cmap(name, spec, original)
            if original != mapped:
                # A map can be shared with another resource. Never replace
                # the shared stream or alter the source side of a spread.
                new = document.get_new_xref()
                document.update_object(new, "<<>>")
                document.update_stream(new, mapped)
                document.xref_set_key(xref, "ToUnicode", f"{new} 0 R")


def repair_embedded_cff_encoding(font, spec) -> None:
    """Use the embedded CFF Encoding when no PDF Encoding overrides it.

    pdfminer handles an embedded Type1 FontFile's encoding, but not the
    equivalent Type1C FontFile3 encoding. In such PDFs it falls back to
    StandardEncoding, turning ordinary ff/ffi ligatures into unknown CIDs.
    The font's own glyph names are authoritative; never infer missing glyphs
    from surrounding words or replace an explicit ToUnicode/Encoding map.
    """
    if getattr(font, "_pdf2zh_cff_encoding_checked", False):
        return
    font._pdf2zh_cff_encoding_checked = True
    if "Encoding" in spec or "ToUnicode" in spec:
        return
    if literal_name(spec.get("Subtype")) != "Type1":
        return
    descriptor = dict_value(spec.get("FontDescriptor", {}))
    if "FontFile3" not in descriptor:
        return
    try:
        stream = stream_value(descriptor["FontFile3"])
        if literal_name(stream.get("Subtype")) != "Type1C":
            return
        cff = CFFFontSet()
        cff.decompile(BytesIO(stream.get_data()), None)
        if len(cff.fontNames) != 1:
            return
        encoding = cff[cff.fontNames[0]].Encoding
        if not isinstance(encoding, list):
            return
        recovered = {}
        for cid, name in enumerate(encoding):
            if name == ".notdef":
                continue
            try:
                recovered[cid] = name2unicode(name)
            except (KeyError, ValueError):
                continue
        if recovered:
            font.cid2unicode = {**font.cid2unicode, **recovered}
    except (AttributeError, KeyError, TypeError, ValueError, IndexError, EOFError):
        # Malformed/unsupported font programs retain the original glyph path.
        return
