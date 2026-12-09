import type { ReactNode } from 'react'
export default function RootLayout({children}:{children:ReactNode}){return <html lang="zh-CN"><body style={{fontFamily:'system-ui',maxWidth:900,margin:'3rem auto'}}>{children}</body></html>}
