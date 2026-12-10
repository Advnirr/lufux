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
source=('main.py' 'i18n.py' 'windows_logic.py' 'windows_togo_logic.py' 'bcd_logic.py' 'speed_logic.py' 'universal_logic.py' 'deps_logic.py' 'iso_logic.py' 'udisks_logic.py' 'io.github.Advnirr.Lufux.desktop' 'io.github.Advnirr.Lufux.metainfo.xml' 'lufux.svg')
sha256sums=('ecea3ffc0dbd600aa5468adb249b16003e982a8910770316f0f06d43fb260d39'
            'f2f928cb756387fbd4873ac65f6773e369009944e8217dd8afd485a373e5b974'
            'efac92b95397904d686aa7ce9bcf2aa6c45dc6a27e13942dd01486b37c26a09b'
            'b5a30553fb764d63560103af875d259c6cc1afbc62ae755d0f724f5915e0a0a6'
            'ad3a9a1197c74e997fceb663a2d5d53247a83d923cd5766ccf4212699e69302a'
            'd3d103f67935891f34d1738b64035ec9cfc6a74d62237cd59ffa257866049179'
            'b95cff5e00a3f7a87b57ab11d48b7140dc8e84ba0285cd064d2e7dca4f263485'
            '44e7e076d6d6df5c1dc42669c4135db252e9d3807e81da5f85d2ff969bdad619'
            '10a0e394a9bf295183d20ba6b533a327faa8f7e78e6d98ad0f8c92996b878471'
            '52513eb5b56a8793720eb45ac5c932e33d9774f0a52b89bdb3f0648a1c7a419b'
            'ff789307ddc3fc782a201da2e5628b6cd6418d38f7d31f8cb06dfb7d38cefd99'
            'fc83237a84ab6a988e57f5df10b0289f566c0ed4663a1a1dbab3ad8feefcdfa8'
            '706e7d7c0ea396617b8cb9f15890cb616ceafab98237d7296c5b3c6aaba3fb2e')

package() {
    sh "${startdir}/packaging/install.sh" "${pkgdir}"
}
