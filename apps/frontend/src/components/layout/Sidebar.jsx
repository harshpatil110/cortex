import { NavLink } from 'react-router-dom'
import {
  LayoutDashboard,
  Search,
  Network,
  MessageSquare,
  BookOpen,
} from 'lucide-react'
import { cn } from '../../lib/utils'

export function Sidebar() {
  const navItems = [
    { name: 'Dashboard', path: '/dashboard', icon: LayoutDashboard },
    { name: 'Search', path: '/search', icon: Search },
    { name: 'Knowledge Graph', path: '/graph', icon: Network },
    { name: 'Chat', path: '/chat', icon: MessageSquare },
    { name: 'Syllabus', path: '/syllabus', icon: BookOpen },
  ]

  return (
    <div className='flex h-full w-14 md:w-64 shrink-0 flex-col border-r border-stone-200 bg-[#FAFAF9] px-1 md:px-4 py-8'>
      <div className='hidden md:block mb-10 px-2'>
        <h1 className='font-display text-2xl font-bold tracking-tight text-stone-900'>
          Cortex
        </h1>
      </div>

      <nav className='flex-1 space-y-1'>
        {navItems.map((item) => (
          <NavLink
            key={item.name}
            to={item.path}
            aria-label={item.name}
            title={item.name}
            className={({ isActive }) =>
              cn(
                'flex items-center gap-3 rounded-sm px-3 py-2 text-sm font-medium transition-colors',
                isActive
                  ? 'bg-blue-50 text-blue-800'
                  : 'text-stone-600 hover:bg-stone-100 hover:text-stone-900'
              )
            }
          >
            <item.icon className='h-4 w-4' />
            <span className='hidden md:inline'>{item.name}</span>
          </NavLink>
        ))}
      </nav>
    </div>
  )
}
