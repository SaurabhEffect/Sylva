// Hide the console window that Windows would otherwise open next to a release build.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    sylva_lib::run();
}
