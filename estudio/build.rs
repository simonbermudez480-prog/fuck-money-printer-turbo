fn main() {
    println!("cargo:rerun-if-changed=assets/icono.ico");
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        let mut res = winresource::WindowsResource::new();
        res.set_icon("assets/icono.ico").set("ProductName", "Videos Educativos").set("FileDescription", "Videos Educativos");
        // Sin el SDK de Windows la aplicación funciona igual, solo que con el icono genérico.
        if let Err(e) = res.compile() {
            println!("cargo:warning=Sin icono en el ejecutable: {e}");
        }
    }
}
