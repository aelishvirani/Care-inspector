import {
  useCallback,
  useEffect,
  useState,
} from 'react'

import {
  getPrinters,
} from '../services/printerService'


const REFRESH_INTERVAL = 5000


// Pages with Start/Stop pass a shorter interval so a confirmed result and
// the next reading appear within a second or two.
export function usePrinters({ refreshInterval = REFRESH_INTERVAL } = {}) {
  const [printers, setPrinters] =
    useState([])

  const [loading, setLoading] =
    useState(true)

  const [error, setError] =
    useState(null)


  const refresh = useCallback(
    async () => {
      try {
        const data =
          await getPrinters()

        setPrinters(data)
        setError(null)

      } catch (err) {
        console.error(err)

        setError(
          'Unable to load printers'
        )

      } finally {
        setLoading(false)
      }
    },
    []
  )


  useEffect(() => {
    refresh()

    const interval = setInterval(
      refresh,
      refreshInterval
    )

    return () =>
      clearInterval(interval)

  }, [refresh, refreshInterval])


  return {
    printers,
    loading,
    error,
    refresh,
  }
}
