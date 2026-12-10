pkgname=lufux-git
pkgver=1.4.2
pkgrel=1
pkgdesc="Create bootable USB drives on Linux, including Windows To Go"
arch=('any')
url="https://github.com/Advnirr/lufux"
license=('GPL-3.0-or-later')
depends=('python-gobject' 'gtk4' 'libadwaita' 'wimlib' 'dosfstools' 'ntfs-3g' 'udisks2')
optdepends=('grub: boot MBR/NTFS Windows media on Legacy BIOS')
makedepends=('gettext')
provides=('lufux')
conflicts=('lufux')
source=('main.py' 'i18n.py' 'windows_logic.py' 'windows_togo_logic.py' 'bcd_logic.py' 'speed_logic.py' 'universal_logic.py' 'deps_logic.py' 'iso_logic.py' 'udisks_logic.py' 'io.github.Advnirr.Lufux.desktop' 'io.github.Advnirr.Lufux.metainfo.xml' 'lufux.svg' 'packaging/install.sh' 'po/ru.po' 'po/de.po')
sha256sums=('c760d41385c3efc416f89c8db71a5589ceaa86e2c6c2ef2dac6757615b427613'
            'f2f928cb756387fbd4873ac65f6773e369009944e8217dd8afd485a373e5b974'
            'a0bac9a418a95d6463bc00c18988505710c1243ffd5b1001d5e277b43943d4e3'
            '4fd310d5aa38bdaea05debdc993baa881b3e766e805d271b22094a75d9b0ff57'
            'ad3a9a1197c74e997fceb663a2d5d53247a83d923cd5766ccf4212699e69302a'
            'd3d103f67935891f34d1738b64035ec9cfc6a74d62237cd59ffa257866049179'
            'b95cff5e00a3f7a87b57ab11d48b7140dc8e84ba0285cd064d2e7dca4f263485'
            '44e7e076d6d6df5c1dc42669c4135db252e9d3807e81da5f85d2ff969bdad619'
            '10a0e394a9bf295183d20ba6b533a327faa8f7e78e6d98ad0f8c92996b878471'
            '6b9ffcbfe96c095acde477e3f1f046680f188e3e2e40a11c1959e2277a8f53c5'
            'ff789307ddc3fc782a201da2e5628b6cd6418d38f7d31f8cb06dfb7d38cefd99'
            'fc83237a84ab6a988e57f5df10b0289f566c0ed4663a1a1dbab3ad8feefcdfa8'
            '706e7d7c0ea396617b8cb9f15890cb616ceafab98237d7296c5b3c6aaba3fb2e'
            '015847040ca112a6f1b0f8d7e64a682076204ccfc00c96d58373fa86d17326b8'
            'e72d7335b59c34fb554b56cd645010c9373724a6112dae430e7fc731f3c11362'
            '085ddc2b50bacff9541fdcb71f16f1f150f4e2e3354fc3fa8f3f1e129f9c252c')

package() {
    local _stage="${srcdir}/_stage"
    rm -rf "${_stage}"
    install -d "${_stage}/po"
    cp -L "${srcdir}"/*.py \
        "${srcdir}/io.github.Advnirr.Lufux.desktop" \
        "${srcdir}/io.github.Advnirr.Lufux.metainfo.xml" \
        "${srcdir}/lufux.svg" \
        "${_stage}/"
    cp -L "${srcdir}"/*.po "${_stage}/po/"
    sh "${srcdir}/install.sh" "${pkgdir}" "${_stage}"
}
